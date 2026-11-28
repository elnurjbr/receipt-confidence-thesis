# decisions.py - confidence, decisions S0-S3, re-read with guardrails G1 and G2
# Elnur Jabbarov, RTU bachelor thesis (receipt data extraction)

import copy

from rules import *
from reading import *


# my assumptions (S2 and S3 use them, they are guesses)
PROVISIONAL = {
    "weights_initial": {"cross": 0.4, "evidence": 0.3, "rule": 0.3},
    "weights_after": {"cross": 0.25, "repeat": 0.15, "evidence": 0.3, "rule": 0.3},
    # (minimum confidence, chance of error)
    "p_error_table": [(0.9, 0.005), (0.6, 0.05), (0.3, 0.20), (0.0, 0.50)],
    # how much it costs (EUR) if a wrong value of this field is approved
    "error_cost": {"total": 20.0, "subtotal": 10.0, "tax": 10.0, "service": 10.0,
                   "discount": 10.0, "item_price": 2.0},
    "review_cost": 0.40,            # one check by a human
    "uncertain_threshold": 0.9,     # S3 re-reads numbers with confidence below this
    "max_reextraction_rounds": 1,   # only one re-read per receipt
    "reread_call_cost_estimate": 0.001,
}


# ============================================================
# CONFIDENCE (S2 and S3: signals are 1 or 0)
# ============================================================

def rule_signal(field, rules):
    # 1 if all checked rules that use this field passed, otherwise 0
    checked = 0
    for name in rules:
        r = rules[name]
        if field in r["fields"] and r["status"] != "not_applicable":
            checked = checked + 1
            if r["status"] == "failed":
                return 0
    if checked == 0:
        return 0   # nothing could be checked, so no evidence
    return 1


def field_signals(primary, text_rec, ocr_numbers, rules):
    # three signals for every number of the photo reading (primary)
    #   cross    = the reading of the OCR text gives the same number
    #   evidence = the number appears in the OCR text
    #   rule     = the rules that use this number passed
    signals = {}

    for field in AMOUNT_FIELDS:
        value = primary[field]
        if value is None and text_rec[field] is None:
            continue   # not on the receipt in both readings

        if value == text_rec[field]:
            cross = 1
        else:
            cross = 0
        if value is not None and value in ocr_numbers:
            evidence = 1
        else:
            evidence = 0

        signals[field] = {"value": value, "cross": cross, "evidence": evidence,
                          "rule": rule_signal(field, rules)}

    text_items = item_bag(text_rec)
    i = 0
    for item in primary["line_items"]:
        key = item_key(item)
        if text_items.get(key, 0) > 0:
            cross = 1
        else:
            cross = 0
        if item["price"] is not None and item["price"] in ocr_numbers:
            evidence = 1
        else:
            evidence = 0
        signals["item_" + str(i)] = {"value": key, "cross": cross, "evidence": evidence,
                                     "rule": rule_signal("line_items", rules)}
        i = i + 1
    return signals


def confidence(signal, after=False):
    # weighted sum of the signals, e.g. 0.4*cross + 0.3*evidence + 0.3*rule
    if after and "repeat" in signal:
        weights = PROVISIONAL["weights_after"]
    else:
        weights = PROVISIONAL["weights_initial"]
    total = 0
    for name in weights:
        total = total + weights[name] * signal.get(name, 0)
    return round(total, 3)


def p_error(conf):
    # confidence -> chance of error (guessed table)
    for row in PROVISIONAL["p_error_table"]:
        minimum = row[0]
        probability = row[1]
        if conf >= minimum:
            return probability
    return PROVISIONAL["p_error_table"][-1][1]


def field_cost(field):
    # how much a wrong value of this field costs
    if field.startswith("item_"):
        return PROVISIONAL["error_cost"]["item_price"]
    return PROVISIONAL["error_cost"][field]


def expected_error_cost(signals, after=False):
    # E = sum of (chance of error x cost) over all numbers
    E = 0.0
    detail = {}
    for field in signals:
        conf = confidence(signals[field], after)
        p = p_error(conf)
        cost = field_cost(field)
        detail[field] = {"conf": conf, "p_error": p, "risk": round(p * cost, 4)}
        E = E + p * cost
    return round(E, 4), detail


def decide_s1(rules):
    if critical_rules_ok(rules):
        return "approve"
    return "review"


def decide_s2(rules, E):
    # approve only if the rules are OK and the expected loss is below the price of a human check
    if critical_rules_ok(rules) and E < PROVISIONAL["review_cost"]:
        return "approve"
    return "review"


def uncertain_fields(detail):
    # which fields S3 should re-read
    fields = []
    for field in detail:
        if detail[field]["conf"] < PROVISIONAL["uncertain_threshold"]:
            if field.startswith("item_"):
                name = "line_items"
            else:
                name = field
            if name not in fields:
                fields.append(name)
    fields.sort()
    return fields


# ============================================================
# RE-READ WITH GUARDRAILS (S3 and S4)
# ============================================================

def apply_reread(primary, parsed, fields):
    # puts the re-read values into a copy of the original
    # Guardrail G1: never replace a value with null; never accept an item list with missing prices
    new = copy.deepcopy(primary)
    values = {}
    if isinstance(parsed, dict):
        values = parsed.get("values") or {}
    rejected = []

    for field in fields:
        if field == "line_items" and isinstance(values.get("line_items"), list):
            items = coerce_record({"line_items": values["line_items"]})["line_items"]
            all_have_price = True
            for item in items:
                if item["price"] is None:
                    all_have_price = False
            if len(items) > 0 and all_have_price:
                new["line_items"] = items
            else:
                rejected.append("line_items: incomplete list (missing prices)")
        elif field in AMOUNT_FIELDS and field in values:
            value = normalize_amount(values.get(field))
            if value is None and primary.get(field) is not None:
                rejected.append(f"{field}: null would replace {primary.get(field)}")
            else:
                new[field] = value
    return new, rejected


def after_signals(primary_before, new_rec, text_rec, ocr_numbers, quotes, rules_new):
    # S3 signals after the re-read; "repeat" = the re-read gives the same value as before
    signals = field_signals(new_rec, text_rec, ocr_numbers, rules_new)
    items_before = item_bag(primary_before)

    for field in signals:
        signal = signals[field]
        if field.startswith("item_"):
            if items_before.get(signal["value"], 0) > 0:
                signal["repeat"] = 1
            else:
                signal["repeat"] = 0
            continue

        if new_rec[field] == primary_before[field]:
            signal["repeat"] = 1
        else:
            signal["repeat"] = 0

        quote = quotes.get(field)
        if quote is not None:
            quoted_number = normalize_amount(quote)
            if quoted_number is not None and quoted_number == new_rec[field] and quoted_number in ocr_numbers:
                signal["evidence"] = 1
            else:
                signal["evidence"] = 0
    return signals


def keep_original_if_rules_broken(primary, new, rules, rules_after, rejected):
    # Guardrail G2: if the rules passed before, the re-read may not break them
    if critical_rules_ok(rules) and not critical_rules_ok(rules_after):
        rejected.append("G2: re-read broke rules that passed before; original values kept")
        return copy.deepcopy(primary), rules
    return new, rules_after


def values_of(record, fields):
    result = {}
    for f in fields:
        result[f] = record.get(f)
    return result


# ============================================================
# S0-S3 FOR ONE RECEIPT
# ============================================================

def route_all(log, llm=None, image_png=None):
    # S0, S1, S2 and S3 decide on the same reading; only S3 may re-read once
    primary = log["image_rec"]
    text_rec = log["text_rec"]
    ocr_numbers = set(log["ocr_numbers"])

    rules = validate(primary)
    signals = field_signals(primary, text_rec, ocr_numbers, rules)
    E, detail = expected_error_cost(signals)

    out = {}
    out["S0"] = {"decision": "approve", "final": primary, "extra_calls": 0}
    out["S1"] = {"decision": decide_s1(rules), "final": primary, "extra_calls": 0}
    out["S2"] = {"decision": decide_s2(rules, E), "final": primary, "extra_calls": 0, "E": E}
    s3 = {"decision": out["S2"]["decision"], "final": primary, "extra_calls": 0, "E_before": E,
          "reextraction": None, "rules_initial": rules, "signals_initial": signals,
          "detail_initial": detail}
    out["S3"] = s3

    # S3 re-reads only if: S2 says review, some fields are uncertain,
    # no re-read happened yet, and the call is cheaper than the expected loss
    fields = uncertain_fields(detail)
    if s3["decision"] != "review" or len(fields) == 0 or llm is None:
        return out
    if PROVISIONAL["max_reextraction_rounds"] < 1:
        return out
    if PROVISIONAL["reread_call_cost_estimate"] >= E:
        return out

    prompt = PROMPT_REREAD.replace("{fields}", ", ".join(fields))
    call = llm.call("reread", log["receipt_id"], prompt, image_png=image_png)
    parsed, parse_error = parse_llm(call["raw"])
    quotes = {}
    if isinstance(parsed, dict):
        quotes = parsed.get("quotes") or {}

    new, rejected = apply_reread(primary, parsed, fields)
    rules_after = validate(new)
    new, rules_after = keep_original_if_rules_broken(primary, new, rules, rules_after, rejected)

    signals_after = after_signals(primary, new, text_rec, ocr_numbers, quotes, rules_after)
    E_after, detail_after = expected_error_cost(signals_after, after=True)

    conf_before = {}
    for k in detail:
        conf_before[k] = detail[k]["conf"]
    conf_after = {}
    for k in detail_after:
        conf_after[k] = detail_after[k]["conf"]

    s3["decision"] = decide_s2(rules_after, E_after)
    s3["final"] = new
    s3["extra_calls"] = 1
    s3["E_after"] = E_after
    s3["reextraction"] = {
        "fields_requested": fields,
        "original_values": values_of(primary, fields),
        "new_values": values_of(new, fields),
        "confidence_before": conf_before,
        "confidence_after": conf_after,
        "critical_rules_before_ok": critical_rules_ok(rules),
        "critical_rules_after_ok": critical_rules_ok(rules_after),
        "rules_after": rules_after,
        "parse_error": parse_error,
        "guardrail_rejections": rejected,
        "cost_usd": call["cost_usd"],
        "from_cache": call.get("from_cache"),
    }
    return out
