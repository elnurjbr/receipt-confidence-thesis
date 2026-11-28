import json
from s4 import *   # s4 also brings in rules, reading and decisions

def rec(items, subtotal=None, tax=None, total=None, service=None, discount=None):
    return coerce_record({"line_items":[{"name":n,"quantity":q,"price":p} for n,q,p in items],
                          "subtotal":subtotal,"tax":tax,"service":service,"discount":discount,"total":total})
st = lambda r,k: validate(r)[k]["status"]

# normalisation
assert normalize_amount("Rp 12.500")==12500 and normalize_amount("12,500")==12500 and normalize_amount(None) is None
assert normalize_amount("")is None and normalize_amount("-5,000")==-5000

gt = rec([("Nasi goreng",1,35000),("Es teh",1,25000)],60000,6000,66000)
# 1 correct extraction
r = rec([("Es teh",1,25000),("Nasi goreng",1,35000)],60000,6000,66000)
assert st(r,"R2_items_eq_subtotal")=="passed" and st(r,"R3_subtotal_adj_eq_total")=="passed" and critical_rules_ok(validate(r))
assert evaluate(r,gt)["correct"]            # order of items does not matter
# 2 incorrect total
r = rec([("Nasi goreng",1,35000),("Es teh",1,25000)],60000,6000,76000)
assert st(r,"R3_subtotal_adj_eq_total")=="failed" and not critical_rules_ok(validate(r)) and not evaluate(r,gt)["correct"]
# 3a missing tax (treated as 0 -> rule fails here because receipt total includes tax)
r = rec([("Nasi goreng",1,35000),("Es teh",1,25000)],60000,None,66000)
assert st(r,"R3_subtotal_adj_eq_total")=="failed"
# 3b missing subtotal -> R2,R3 not applicable, R4 used
r = rec([("Coffee",1,10000),("Cake",1,15000)],None,None,25000)
v=validate(r); assert v["R2_items_eq_subtotal"]["status"]=="not_applicable" and v["R3_subtotal_adj_eq_total"]["status"]=="not_applicable" and v["R4_items_adj_eq_total"]["status"]=="passed"
# 3c missing total -> R1 fails, cannot approve
r = rec([("Coffee",1,10000)],10000,None,None); assert st(r,"R1_total_present")=="failed" and not critical_rules_ok(validate(r))
# 3d nothing checkable -> not approved
r = rec([],None,None,25000); assert not critical_rules_ok(validate(r))
# 4 inconsistent line items
r = rec([("Nasi goreng",1,35000),("Es teh",1,35000)],60000,6000,66000)
assert st(r,"R2_items_eq_subtotal")=="failed" and not critical_rules_ok(validate(r))
# 5 duplicate line items preserved
gt2 = rec([("Coffee",1,10000),("Coffee",1,10000)],20000,None,20000)
r1 = rec([("Coffee",1,10000)],20000,None,20000)
assert not evaluate(r1,gt2)["line_items_ok"]            # missing duplicate detected
assert st(r1,"R2_items_eq_subtotal")=="failed"          # and the validator notices it too
assert evaluate(rec([("Coffee",1,10000),("Coffee",1,10000)],20000,None,20000),gt2)["correct"]

# ---------- routing with a fake LLM (no API) : Example A and Example B from the design
class FakeLLM:
    def __init__(self, answer): self.answer=answer; self.calls=0
    def call(self, kind, rid, prompt, image_png=None):
        self.calls+=1; return {"raw": json.dumps(self.answer), "cost_usd": 0.0001, "from_cache": False}
ocrA = "NASI GORENG 35,000\nES TEH 25,000\nSUBTOTAL 60,000\nTAX 6,000\nTOTAL 66,000\nCASH 70,000"
logA = {"receipt_id":"A","ocr_numbers":sorted(numbers_in_text(ocrA)),
        "image_rec": rec([("Nasi goreng",1,35000),("Es teh",1,25000)],60000,6000,66000),
        "text_rec":  rec([("Nasi goreng",1,35000),("Es teh",1,25000)],60000,6000,70000)}
outA = route_all(logA, FakeLLM({"values":{"total":"66,000"},"quotes":{"total":"TOTAL 66,000"}}))
print("Example A:", {S:outA[S]["decision"] for S in outA}, "E_before", outA["S3"]["E_before"], "E_after", outA["S3"].get("E_after"))
print("   total conf before/after:", outA["S3"]["reextraction"]["confidence_before"]["total"], outA["S3"]["reextraction"]["confidence_after"]["total"])
ocrB = "SUBTOTAL 60,000\nTAX 6,000\nTOTAL 76,000\nNASI 35,000\nES TEH 25,000"
logB = {"receipt_id":"B","ocr_numbers":sorted(numbers_in_text(ocrB)),
        "image_rec": rec([("Nasi",1,35000),("Es teh",1,25000)],60000,6000,76000),
        "text_rec":  rec([("Nasi",1,35000),("Es teh",1,25000)],60000,6000,76000)}
outB = route_all(logB, FakeLLM({"values":{"subtotal":"60,000","tax":"6,000","total":"76,000"},"quotes":{"total":"TOTAL 76,000"}}))
print("Example B:", {S:outB[S]["decision"] for S in outB})
assert outB["S3"]["decision"]=="review" and outB["S1"]["decision"]=="review" and outB["S0"]["decision"]=="approve"
# summary table with evaluator
gtA = rec([("Nasi goreng",1,35000),("Es teh",1,25000)],60000,6000,66000); gtB = rec([("Nasi",1,35000),("Es teh",1,25000)],60000,6000,66000)
table_rows = summarize_v2([outA, outB], [gtA, gtB], [{"calls": []}, {"calls": []}], strategies=["S0", "S1", "S2", "S3"])
print(json.dumps(table_rows, indent=1))
assert table_rows["S0"]["approved (STP)"] == 2   # S0 approves everything
# guardrails on re-extraction (found in development run 1)
orig = rec([("Baso tahu",1,43181),("Es jeruk",1,13000)],56181,5618,61799)
new, rej = apply_reread(orig, {"values":{"line_items":[{"name":None,"quantity":1,"price":None}],"total":None}}, ["line_items","total"])
assert new["line_items"]==orig["line_items"] and new["total"]==61799 and len(rej)==2   # G1
logG = {"receipt_id":"G","ocr_numbers":[], "image_rec": orig, "text_rec": empty_record()}
outG = route_all(logG, FakeLLM({"values":{"total":"62,000"},"quotes":{}}))
assert outG["S3"]["final"]["total"]==61799 and any("G2" in r for r in outG["S3"]["reextraction"]["guardrail_rejections"])  # G2

# ---- S4: evidence states and calibration
assert cross_state(61799, None) == "unavailable"
assert cross_state(5000, 5000) == "confirmed"
assert cross_state(5000, 5800) == "conflicting"
assert evidence_state(5000, {5000, 5800}, usable=True) == "confirmed"
assert evidence_state(45000, {1200, 3400}, usable=True) == "not_found"
assert evidence_state(61799, {1, 2, 4, 7}, usable=False) == "unavailable"

# train_6-like receipt: OCR garbage, Gemini correct, math passes
t6 = rec([("Baso tahu",1,43181),("Es jeruk",1,13000)],56181,5618,61799)
log6 = {"receipt_id":"t6","image_rec":t6,"text_rec":empty_record(),"ocr_numbers":[1,2,4,7],"ocr_conf":25.0}
assert ocr_is_usable(log6, t6, threshold=60) is False
st6 = field_states(t6, empty_record(), {1,2,4,7}, validate(t6), usable=False)
assert st6["total"] == {"value":61799,"cross":"unavailable","evidence":"unavailable","rule":"passed"}
# a usable OCR that found one of Gemini's numbers
assert ocr_is_usable({"ocr_numbers":[5000],"ocr_conf":10.0}, rec([("Water",1,5000)],5000,None,5000), 60) is True

# calibration: 30 examples of the train_6 combination, never wrong -> low chance of error
examples = [(st6["total"], True)] * 30
table = build_table(examples)
p, key = lookup_p_error(table, st6["total"])
assert key == "unavailable | unavailable | passed" and p < 0.02
# a combination that was never seen falls back to a coarser group, or to p_unknown
p_rare, key_rare = lookup_p_error(table, {"cross":"conflicting","evidence":"not_found","rule":"passed"})
assert p_rare == S4_SETTINGS["p_unknown"] and key_rare == "not enough examples"

# S4 with a well-supported table approves the train_6-like receipt; S2 does not
many = [(s, True) for s in st6.values()] * 60
table6 = build_table(many)
out = route_all_s0_s4(log6, table6, threshold=60, llm=None)
assert out["S2"]["decision"] == "review" and out["S4"]["decision"] == "approve"
# the hard wall stays: a failed rule is never approved by S4
bad = rec([("Baso tahu",1,43181),("Es jeruk",1,13000)],56181,5618,70000)
logb = {"receipt_id":"tb","image_rec":bad,"text_rec":empty_record(),"ocr_numbers":[],"ocr_conf":20.0}
assert route_s4(logb, table6, 60)["decision"] == "review"

# ---- amounts with cents (any currency) and free items
assert normalize_amount("399.000,00") == 399000      # CORD answer with ',00'
assert normalize_amount("Rp 61.799") == 61799        # rupiah thousands
assert normalize_amount("3,50") == 3.5               # euro cents
assert normalize_amount("12,500.75") == 12500.75     # US style
euro = rec([("Coffee",1,"1.10"),("Cake",1,"2.20")], "3.30", None, "3.30")
assert validate(euro)["R2_items_eq_subtotal"]["status"] == "passed"   # 1.10 + 2.20 = 3.30 with rounding
bag_receipt = rec([("Baso",1,23000),("Plastic bag",1,0)], 23000, None, 23000)
gt_no_bag = rec([("Baso",1,23000)], 23000, None, 23000)
assert evaluate(bag_receipt, gt_no_bag)["correct"] is True                # a free item is not an error
# item names that come as a list do not crash the evaluator
list_name = coerce_record({"line_items": [{"name": ["Nasi", "Goreng"], "quantity": 1, "price": 25000}], "total": 25000})
assert list_name["line_items"][0]["name"] == "Nasi Goreng"
assert evaluate(list_name, list_name)["correct"] is True
print("ALL TESTS PASSED")
