# s4.py - S4: three evidence states, error chances counted from data, results tables
# Elnur Jabbarov, RTU bachelor thesis (receipt data extraction)

from rules import *
from reading import *
from decisions import *


# ============================================================
# S4: THREE EVIDENCE STATES + ERROR CHANCES COUNTED FROM DATA
# ============================================================

S4_SETTINGS = {
    "ocr_conf_threshold": 60,   # Tesseract word confidence (the notebook chooses it on calibration data)
    "min_count": 10,            # a combination needs at least 10 examples to be trusted
    "p_floor": 0.005,           # never use a chance of error below 0.5%
    "p_unknown": 0.5,           # not enough similar examples: be careful (50%)
    "uncertain_p": 0.05,        # numbers with a chance of error of 5% or more are re-read
}


# --- step 1: is the OCR usable? (once per receipt)

def gemini_amounts(record):
    # all amounts Gemini read (amount fields and item prices), 0 is ignored
    values = []
    for f in AMOUNT_FIELDS:
        if record[f] is not None and record[f] != 0:
            values.append(record[f])
    for item in record["line_items"]:
        if item["price"] is not None and item["price"] != 0:
            values.append(item["price"])
    return values


def ocr_is_usable(log, primary, threshold):
    # usable if the OCR shows at least one of Gemini's numbers,
    # or Tesseract itself was confident enough about its words
    numbers = set(log["ocr_numbers"])
    for v in gemini_amounts(primary):
        if v in numbers:
            return True
    conf = log.get("ocr_conf")
    if conf is None:
        return False
    return conf >= threshold


# --- step 2: the three states

def cross_state(value, other_value):
    # value = photo reading, other_value = reading of the OCR text
    if other_value is None:
        return "unavailable"    # the second reading found nothing
    if other_value == value:
        return "confirmed"
    return "conflicting"        # the second reading found a different number


def evidence_state(value, ocr_numbers, usable):
    if value is not None and value in ocr_numbers:
        return "confirmed"
    if not usable:
        return "unavailable"    # the OCR could not see
    return "not_found"          # the OCR could see, but the number is not there


def rule_state(field, rules):
    checked = 0
    for name in rules:
        r = rules[name]
        if field in r["fields"] and r["status"] != "not_applicable":
            checked = checked + 1
            if r["status"] == "failed":
                return "failed"
    if checked == 0:
        return "not_applicable"
    return "passed"


def field_states(primary, text_rec, ocr_numbers, rules, usable):
    # the combination (cross, evidence, rule) for every number of the photo reading
    states = {}
    for field in AMOUNT_FIELDS:
        value = primary[field]
        if value is None and text_rec[field] is None:
            continue
        states[field] = {"value": value,
                         "cross": cross_state(value, text_rec[field]),
                         "evidence": evidence_state(value, ocr_numbers, usable),
                         "rule": rule_state(field, rules)}

    text_items = item_bag(text_rec)
    i = 0
    for item in primary["line_items"]:
        key = item_key(item)
        if len(text_rec["line_items"]) == 0:
            cross = "unavailable"
        elif text_items.get(key, 0) > 0:
            cross = "confirmed"
        else:
            cross = "conflicting"
        states["item_" + str(i)] = {"value": key,
                                    "cross": cross,
                                    "evidence": evidence_state(item["price"], ocr_numbers, usable),
                                    "rule": rule_state("line_items", rules)}
        i = i + 1
    return states


# --- step 3: calibration = counting how often each combination was wrong

def support_group(cross, evidence):
    # a bigger group, used when a combination has too few examples
    if cross == "conflicting" or evidence == "not_found":
        return "warning"
    if cross == "confirmed" or evidence == "confirmed":
        return "support"
    return "no_information"


def table_keys(state):
    # first the exact combination, then its group
    c = state["cross"]
    e = state["evidence"]
    r = state["rule"]
    exact = c + " | " + e + " | " + r
    group = support_group(c, e) + " | " + r
    return [exact, group]


def field_is_correct(field, state, gt):
    # evaluator only: is this one number the same as in the correct answer?
    if field.startswith("item_"):
        key = tuple(state["value"])
        if key[1] == 0:
            return True    # an item with price 0 is not counted as an error
        return item_bag(gt).get(key, 0) > 0
    return state["value"] == gt[field]


def calibration_examples(logs, gts, threshold):
    # one example per number of every calibration receipt: (states, was it correct?)
    examples = []
    for k in range(len(logs)):
        log = logs[k]
        primary = log["image_rec"]
        rules = validate(primary)
        usable = ocr_is_usable(log, primary, threshold)
        states = field_states(primary, log["text_rec"], set(log["ocr_numbers"]), rules, usable)
        for field in states:
            correct = field_is_correct(field, states[field], gts[k])
            examples.append((states[field], correct))
    return examples


def build_table(examples):
    # counts how many numbers had each combination (and each group), and how many were wrong
    seen = {}
    wrong = {}
    for example in examples:
        state = example[0]
        correct = example[1]
        for key in table_keys(state):
            seen[key] = seen.get(key, 0) + 1
            if correct:
                wrong[key] = wrong.get(key, 0)
            else:
                wrong[key] = wrong.get(key, 0) + 1

    table = {}
    for key in seen:
        # chance of error = (wrong + 0.5) / (seen + 1)
        # the small +0.5 and +1 are a safety margin, so "0 wrong out of 19" does not become 0%
        p = (wrong[key] + 0.5) / (seen[key] + 1)
        if p < S4_SETTINGS["p_floor"]:
            p = S4_SETTINGS["p_floor"]
        table[key] = {"seen": seen[key], "wrong": wrong[key], "p_error": round(p, 4)}
    return table


def lookup_p_error(table, state):
    # use the exact combination if it has enough examples, else its group, else be careful
    for key in table_keys(state):
        if key in table and table[key]["seen"] >= S4_SETTINGS["min_count"]:
            return table[key]["p_error"], key
    return S4_SETTINGS["p_unknown"], "not enough examples"


def expected_error_cost_s4(states, table):
    # E = sum of (counted chance of error x cost) over all numbers
    E = 0.0
    detail = {}
    for field in states:
        p, used = lookup_p_error(table, states[field])
        cost = field_cost(field)
        detail[field] = {"p_error": p, "risk": round(p * cost, 4), "table_entry": used}
        E = E + p * cost
    return round(E, 4), detail


def decide_s4_initial(log, table, threshold):
    # S4 without a re-read (no API needed)
    primary = log["image_rec"]
    rules = validate(primary)
    usable = ocr_is_usable(log, primary, threshold)
    states = field_states(primary, log["text_rec"], set(log["ocr_numbers"]), rules, usable)
    E, detail = expected_error_cost_s4(states, table)
    decision = decide_s2(rules, E)   # same rule as S2: rules OK and E < review cost
    return decision, E, rules, usable, states, detail


def choose_ocr_threshold(logs, gts, candidates=[30, 40, 50, 60, 70, 80]):
    # tries every threshold on the CALIBRATION receipts only and keeps the cheapest one
    # (cheapest = human checks + wrong approvals, with the assumed prices)
    report = []
    for threshold in candidates:
        table = build_table(calibration_examples(logs, gts, threshold))
        approved = 0
        wrong = 0
        for k in range(len(logs)):
            decision = decide_s4_initial(logs[k], table, threshold)[0]
            if decision == "approve":
                approved = approved + 1
                if not evaluate(logs[k]["image_rec"], gts[k])["correct"]:
                    wrong = wrong + 1
        reviews = len(logs) - approved
        cost = reviews * PROVISIONAL["review_cost"] + wrong * PROVISIONAL["error_cost"]["total"]
        report.append({"threshold": threshold, "approved": approved, "wrong_approved": wrong,
                       "assumed_cost_EUR": round(cost, 2)})

    # the cheapest; if two are equally cheap: fewer wrong approvals, then more approvals
    best = report[0]
    for row in report[1:]:
        if row["assumed_cost_EUR"] < best["assumed_cost_EUR"]:
            best = row
        elif row["assumed_cost_EUR"] == best["assumed_cost_EUR"]:
            if row["wrong_approved"] < best["wrong_approved"]:
                best = row
            elif row["wrong_approved"] == best["wrong_approved"] and row["approved"] > best["approved"]:
                best = row
    return best["threshold"], report


# --- step 4: S4 for one receipt

def route_s4(log, table, threshold, llm=None, image_png=None):
    # S4 = S3 with evidence states and the counted table instead of the guessed formula
    # the same: failed rule = never approve, E < 0.40, one re-read, guardrails G1 and G2
    primary = log["image_rec"]
    text_rec = log["text_rec"]
    ocr_numbers = set(log["ocr_numbers"])

    decision, E, rules, usable, states, detail = decide_s4_initial(log, table, threshold)
    s4 = {"decision": decision, "final": primary, "extra_calls": 0, "E_before": E,
          "ocr_usable": usable, "states_initial": states, "detail_initial": detail,
          "rules_initial": rules, "reextraction": None}

    # fields to re-read: chance of error 5% or more
    fields = []
    for field in detail:
        if detail[field]["p_error"] >= S4_SETTINGS["uncertain_p"]:
            if field.startswith("item_"):
                name = "line_items"
            else:
                name = field
            if name not in fields:
                fields.append(name)
    fields.sort()

    if decision != "review" or len(fields) == 0 or llm is None:
        return s4
    if PROVISIONAL["max_reextraction_rounds"] < 1:
        return s4
    if PROVISIONAL["reread_call_cost_estimate"] >= E:
        return s4

    # same re-read question as S3, so a saved S3 answer can be reused
    prompt = PROMPT_REREAD.replace("{fields}", ", ".join(fields))
    call = llm.call("reread", log["receipt_id"], prompt, image_png=image_png)
    parsed, parse_error = parse_llm(call["raw"])

    new, rejected = apply_reread(primary, parsed, fields)
    rules_after = validate(new)
    new, rules_after = keep_original_if_rules_broken(primary, new, rules, rules_after, rejected)

    usable_after = ocr_is_usable(log, new, threshold)
    states_after = field_states(new, text_rec, ocr_numbers, rules_after, usable_after)
    E_after, detail_after = expected_error_cost_s4(states_after, table)

    s4["decision"] = decide_s2(rules_after, E_after)
    s4["final"] = new
    s4["extra_calls"] = 1
    s4["E_after"] = E_after
    s4["reextraction"] = {"fields_requested": fields,
                          "original_values": values_of(primary, fields),
                          "new_values": values_of(new, fields),
                          "rules_after": rules_after,
                          "parse_error": parse_error,
                          "guardrail_rejections": rejected,
                          "cost_usd": call["cost_usd"],
                          "seconds": call.get("seconds", 0),
                          "from_cache": call.get("from_cache")}
    return s4


def route_all_s0_s4(log, table, threshold, llm=None, image_png=None):
    # S0-S3 exactly as before, plus S4
    out = route_all(log, llm=llm, image_png=image_png)
    out["S4"] = route_s4(log, table, threshold, llm=llm, image_png=image_png)
    return out


# ============================================================
# RESULTS TABLE (week 2)
# ============================================================

def summarize_v2(results, gts, logs, usd_to_eur=0.92, strategies=["S0", "S1", "S2", "S3", "S4"]):
    # one row per strategy; the correct answers are used only here
    # processing time = OCR + the two readings + the re-read (seconds per receipt)
    # total estimated cost = API cost + assumed human checks + assumed cost of wrong approvals
    n = len(results)

    initial_cost = 0.0
    initial_seconds = 0.0
    for log in logs:
        initial_seconds = initial_seconds + log.get("ocr_seconds", 0)
        for c in log["calls"]:
            initial_cost = initial_cost + c["cost_usd"]
            initial_seconds = initial_seconds + c.get("seconds", 0)

    rows = {}
    for S in strategies:
        approved = 0
        wrong_approved = 0
        correct_to_review = 0
        wrong_to_review = 0
        extra_calls = 0
        extra_cost = 0.0
        extra_seconds = 0.0
        for k in range(n):
            d = results[k][S]
            is_correct = evaluate(d["final"], gts[k])["correct"]
            extra_calls = extra_calls + d.get("extra_calls", 0)
            reread = d.get("reextraction")
            if reread:
                extra_cost = extra_cost + reread.get("cost_usd", 0)
                extra_seconds = extra_seconds + reread.get("seconds", 0)
            if d["decision"] == "approve":
                approved = approved + 1
                if not is_correct:
                    wrong_approved = wrong_approved + 1
            elif is_correct:
                correct_to_review = correct_to_review + 1
            else:
                wrong_to_review = wrong_to_review + 1

        api_eur = (initial_cost + extra_cost) * usd_to_eur
        review_eur = (n - approved) * PROVISIONAL["review_cost"]
        error_eur = wrong_approved * PROVISIONAL["error_cost"]["total"]

        stp = None
        silent = None
        seconds_per_receipt = None
        if n > 0:
            stp = round(approved / n, 3)
            silent = round(wrong_approved / n, 3)
            seconds_per_receipt = round((initial_seconds + extra_seconds) / n, 2)
        approval_error = None
        if approved > 0:
            approval_error = round(wrong_approved / approved, 3)

        rows[S] = {
            "receipts": n,
            "approved (STP)": approved,
            "STP_rate": stp,
            "silent_errors": wrong_approved,
            "silent_error_rate": silent,
            "approval_error_rate": approval_error,
            "unnecessary_reviews (correct sent to human)": correct_to_review,
            "caught_errors (wrong sent to human)": wrong_to_review,
            "API_calls": 2 * n + extra_calls,
            "processing_s_per_receipt": seconds_per_receipt,
            "API_cost_EUR": round(api_eur, 4),
            "assumed_review_cost_EUR": round(review_eur, 2),
            "assumed_error_cost_EUR": round(error_eur, 2),
            "total_estimated_cost_EUR": round(api_eur + review_eur + error_eur, 2),
        }
    return rows


def review_cost_sweep(logs, gts, table, threshold, review_costs=[0.40, 1.0, 2.0, 5.0]):
    # no API needed: for different prices of a human check, how many receipts would
    # S2 and S4 approve (without re-read), and how many of them would be wrong?
    original = PROVISIONAL["review_cost"]
    rows = []
    for cost in review_costs:
        PROVISIONAL["review_cost"] = cost
        row = {"review_cost_EUR": cost}
        for name in ["S2", "S4"]:
            approved = 0
            wrong = 0
            for k in range(len(logs)):
                if name == "S2":
                    decision = route_all(logs[k], llm=None)["S2"]["decision"]
                else:
                    decision = decide_s4_initial(logs[k], table, threshold)[0]
                if decision == "approve":
                    approved = approved + 1
                    if not evaluate(logs[k]["image_rec"], gts[k])["correct"]:
                        wrong = wrong + 1
            row[name + "_approved"] = approved
            row[name + "_silent_errors"] = wrong
        rows.append(row)
    PROVISIONAL["review_cost"] = original   # put the real price back
    return rows
