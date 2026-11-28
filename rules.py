# rules.py - numbers, the form, the math rules and the evaluator
# Elnur Jabbarov, RTU bachelor thesis (receipt data extraction)

import re


AMOUNT_FIELDS = ["subtotal", "tax", "service", "discount", "total"]


# ============================================================
# NORMALISATION (text -> number)
# ============================================================

def normalize_amount(value):
    # 'Rp 12.500' or '12,500' or 12500 -> 12500
    # '399.000,00' -> 399000 and '3,50' -> 3.5 (2 digits after the last dot or comma = cents)
    # empty -> None (not 0!)
    # '-5,000' or '(5,000)' -> -5000
    if value is None:
        return None
    if isinstance(value, (int, float)):
        if value == int(value):
            return int(value)
        return round(value, 2)

    text = str(value).strip()
    if text == "":
        return None

    is_negative = False
    if text.startswith("-"):
        is_negative = True
    if text.startswith("(") and text.endswith(")"):
        is_negative = True

    # keep only digits, dots and commas
    core = re.sub(r"[^0-9.,]", "", text)
    if re.sub(r"[^0-9]", "", core) == "":
        return None

    # cents: the text ends with a dot or comma and exactly 2 digits, e.g. '3,50' or '399.000,00'
    cents = 0
    if re.search(r"[.,][0-9][0-9]$", core):
        cents = int(core[-2:])
        core = core[:-3]

    # everything else is the whole amount (dots and commas there are thousand separators)
    digits = re.sub(r"[^0-9]", "", core)
    if digits == "":
        digits = "0"

    number = int(digits)
    if cents > 0:
        number = round(number + cents / 100, 2)
    if is_negative:
        number = -number
    return number


def normalize_qty(value):
    # quantity like '2' or '2x' -> 2
    if value is None:
        return None
    if str(value).strip() == "":
        return None
    numbers = re.findall(r"\d+", str(value))
    if len(numbers) == 0:
        return None
    return int(numbers[0])


def numbers_in_text(text):
    # all amounts that appear in the OCR text (used for the evidence signal)
    found = set()
    if text is None:
        text = ""
    tokens = re.findall(r"\d[\d.,]*\d|\d", text)
    for token in tokens:
        number = normalize_amount(token)
        if number is not None:
            found.add(number)
    return found


# ============================================================
# THE FORM (schema)
# ============================================================

def empty_record():
    return {"line_items": [], "subtotal": None, "tax": None, "service": None,
            "discount": None, "total": None}


def coerce_record(answer):
    # puts any answer into our fixed form; a missing field stays None
    record = empty_record()
    if not isinstance(answer, dict):
        return record   # broken answer -> empty form, no crash

    for field in AMOUNT_FIELDS:
        record[field] = normalize_amount(answer.get(field))

    # the discount is always stored as a positive number (the rules subtract it)
    if record["discount"] is not None:
        record["discount"] = abs(record["discount"])

    items = answer.get("line_items")
    if not isinstance(items, list):
        items = []
    for item in items:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        if isinstance(name, list):
            # sometimes a name is a list of words, e.g. ["Nasi", "Goreng"] -> "Nasi Goreng"
            words = []
            for part in name:
                words.append(str(part))
            name = " ".join(words)
        if not name:
            name = None
        elif not isinstance(name, str):
            name = str(name)
        record["line_items"].append({
            "name": name,
            "quantity": normalize_qty(item.get("quantity")),
            "price": normalize_amount(item.get("price")),
        })
    return record


def gt_from_cord(gt_parse):
    # the correct answer from CORD -> our form (only the evaluator uses this)
    menu = gt_parse.get("menu", [])
    if isinstance(menu, dict):
        menu = [menu]
    sub_total = gt_parse.get("sub_total")
    if not isinstance(sub_total, dict):
        sub_total = {}
    total = gt_parse.get("total")
    if not isinstance(total, dict):
        total = {}

    items = []
    for m in menu:
        if isinstance(m, dict):
            items.append({"name": m.get("nm"), "quantity": m.get("cnt"), "price": m.get("price")})

    answer = {
        "line_items": items,
        "subtotal": sub_total.get("subtotal_price"),
        "tax": sub_total.get("tax_price"),
        "service": sub_total.get("service_price"),
        "discount": sub_total.get("discount_price"),
        "total": total.get("total_price"),
    }
    return coerce_record(answer)


def item_key(item):
    # an item is compared by (quantity, price); missing quantity counts as 1
    quantity = item["quantity"]
    if quantity is None:
        quantity = 1
    return (quantity, item["price"])


def item_bag(record):
    # counts the items: {(quantity, price): how many times}
    # so the order does not matter, but duplicates (2 coffees) are kept
    bag = {}
    for item in record["line_items"]:
        key = item_key(item)
        if key in bag:
            bag[key] = bag[key] + 1
        else:
            bag[key] = 1
    return bag


# ============================================================
# THE MATH RULES (validator)
# ============================================================

def make_rule(status, reason, fields):
    return {"status": status, "reason": reason, "fields": fields}


def validate(rec):
    # checks rules R1-R4; every rule is "passed", "failed" or "not_applicable"
    results = {}

    # sum of the item prices
    prices = []
    for item in rec["line_items"]:
        if item["price"] is not None:
            prices.append(item["price"])
    if len(prices) > 0:
        items_sum = round(sum(prices), 2)   # round, so that cents add up correctly
    else:
        items_sum = None

    # tax + service - discount (a missing one counts as 0)
    tax = rec["tax"]
    if tax is None:
        tax = 0
    service = rec["service"]
    if service is None:
        service = 0
    discount = rec["discount"]
    if discount is None:
        discount = 0
    adjustments = round(tax + service - discount, 2)

    # R1: is there a total?
    if rec["total"] is not None:
        results["R1_total_present"] = make_rule("passed", "total present", ["total"])
    else:
        results["R1_total_present"] = make_rule("failed", "total missing", ["total"])

    # R2: items = subtotal
    r2_fields = ["line_items", "subtotal"]
    if items_sum is None or rec["subtotal"] is None:
        results["R2_items_eq_subtotal"] = make_rule("not_applicable", "line items or subtotal missing", r2_fields)
    else:
        if items_sum == rec["subtotal"]:
            status = "passed"
        else:
            status = "failed"
        reason = f"items {items_sum} vs subtotal {rec['subtotal']}"
        results["R2_items_eq_subtotal"] = make_rule(status, reason, r2_fields)

    # R3: subtotal + tax + service - discount = total
    if rec["subtotal"] is None or rec["total"] is None:
        results["R3_subtotal_adj_eq_total"] = make_rule("not_applicable", "subtotal or total missing", AMOUNT_FIELDS)
    else:
        calculated = round(rec["subtotal"] + adjustments, 2)
        if calculated == rec["total"]:
            status = "passed"
        else:
            status = "failed"
        reason = (f"{rec['subtotal']} + adj {adjustments} = {calculated} vs total {rec['total']} "
                  f"(missing tax/service/discount treated as 0)")
        results["R3_subtotal_adj_eq_total"] = make_rule(status, reason, AMOUNT_FIELDS)

    # R4: only when there is no subtotal: items + tax + service - discount = total
    r4_fields = ["line_items", "tax", "service", "discount", "total"]
    if rec["subtotal"] is not None:
        results["R4_items_adj_eq_total"] = make_rule("not_applicable", "subtotal present, R3 used instead",
                                                     ["line_items", "total"])
    elif items_sum is None or rec["total"] is None:
        results["R4_items_adj_eq_total"] = make_rule("not_applicable", "line items or total missing",
                                                     ["line_items", "total"])
    else:
        calculated = round(items_sum + adjustments, 2)
        if calculated == rec["total"]:
            status = "passed"
        else:
            status = "failed"
        reason = f"items {items_sum} + adj {adjustments} = {calculated} vs total {rec['total']}"
        results["R4_items_adj_eq_total"] = make_rule(status, reason, r4_fields)

    return results


def critical_rules_ok(rules):
    # OK only if no rule failed AND R3 or R4 really passed
    for name in rules:
        if rules[name]["status"] == "failed":
            return False
    if rules["R3_subtotal_adj_eq_total"]["status"] == "passed":
        return True
    if rules["R4_items_adj_eq_total"]["status"] == "passed":
        return True
    return False


# ============================================================
# EVALUATOR (the only place where the correct answers are used)
# ============================================================

def without_free_items(record):
    # a copy of the record without items that cost 0 (only used when comparing with the correct answer)
    items = []
    for item in record["line_items"]:
        if item["price"] != 0:
            items.append(item)
    return {"line_items": items}


def evaluate(rec, gt):
    # a receipt is correct only if all amounts and all (quantity, price) items match
    fields_ok = {}
    all_fields_ok = True
    for field in AMOUNT_FIELDS:
        fields_ok[field] = (rec[field] == gt[field])
        if not fields_ok[field]:
            all_fields_ok = False
    # items with price 0 (e.g. a free plastic bag) are not compared
    items_ok = (item_bag(without_free_items(rec)) == item_bag(without_free_items(gt)))

    # item names are not critical, we only report how many match
    gt_names = {}
    for item in gt["line_items"]:
        name = (item["name"] or "").strip().lower()
        gt_names[name] = gt_names.get(name, 0) + 1
    rec_names = {}
    for item in rec["line_items"]:
        name = (item["name"] or "").strip().lower()
        rec_names[name] = rec_names.get(name, 0) + 1
    matched = 0
    for name in gt_names:
        matched = matched + min(gt_names[name], rec_names.get(name, 0))
    total_names = len(gt["line_items"])
    if total_names < 1:
        total_names = 1
    name_share = matched / total_names

    return {"correct": all_fields_ok and items_ok,
            "fields": fields_ok,
            "line_items_ok": items_ok,
            "item_name_match_share": round(name_share, 3)}
