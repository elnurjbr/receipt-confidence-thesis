# reading.py - OCR (Tesseract) and Gemini; every Gemini answer is saved in the cache folder
# Elnur Jabbarov, RTU bachelor thesis (receipt data extraction)

import json
import re
import os
import time
import hashlib

from rules import *


# ============================================================
# READING: prompts, Gemini, OCR
# ============================================================

SCHEMA_TEXT = ('{"line_items": [{"name": str, "quantity": int|null, "price": int|null}], '
               '"subtotal": int|null, "tax": int|null, "service": int|null, "discount": int|null, '
               '"total": int|null}')

PROMPT_BASE = ("You extract data from a receipt. Return ONLY JSON with this schema: " + SCHEMA_TEXT +
               ". 'price' is the line total of an item. Use null if a field is not printed on the receipt "
               "(never 0 for a missing field). Copy values exactly as printed; do not calculate or correct them.")

PROMPT_TEXT = PROMPT_BASE + "\nThe receipt text (from OCR) is:\n{ocr}"

PROMPT_IMAGE = PROMPT_BASE + "\nThe receipt is in the attached image."

PROMPT_REREAD = ("Look at the receipt image again and re-read ONLY these fields: {fields}. "
                 "Read what is printed; do not change values to make the arithmetic work. "
                 "Return ONLY JSON: {\"values\": {<field>: value|null, ...}, "
                 "\"quotes\": {<field>: \"exact text you read\"}}. "
                 "If line_items is requested, return the full list in this schema: "
                 "[{\"name\": str, \"quantity\": int|null, \"price\": int|null}], where price is the line total.")

PROMPT_VERSION = "v3"


class ApiLimitReached(Exception):
    # used to stop the run when the free daily limit is used up
    pass


class LLMClient:
    # sends questions to Gemini and saves every answer in the cache folder
    # (if an answer is already saved, it is loaded and Gemini is not asked again)

    def __init__(self, api_key, model_id, price_in_per_1m, price_out_per_1m, cache_dir="cache",
                 thinking_level="low", timeout_s=120, min_interval_s=13, verbose=True,
                 stop_on_failure=False):
        from google import genai
        from google.genai import types
        self.client = genai.Client(api_key=api_key,
                                   http_options=types.HttpOptions(timeout=timeout_s * 1000))
        self.model_id = model_id
        self.price_in = price_in_per_1m
        self.price_out = price_out_per_1m
        self.thinking_level = thinking_level
        self.min_interval_s = min_interval_s    # pause between calls (free tier limit per minute)
        self.verbose = verbose
        self.last_call_time = 0.0
        self.stop_on_failure = stop_on_failure  # True = stop the run instead of saving an empty answer
        self.cache_dir = cache_dir
        os.makedirs(cache_dir, exist_ok=True)

    def cache_path(self, kind, receipt_id, prompt):
        # one file name for every (model, prompt version, kind, receipt, prompt)
        text = f"{self.model_id}|{PROMPT_VERSION}|{kind}|{receipt_id}|{prompt}"
        key = hashlib.sha1(text.encode()).hexdigest()[:16]
        return os.path.join(self.cache_dir, f"{receipt_id}_{kind}_{key}.json")

    def call(self, kind, receipt_id, prompt, image_png=None, max_technical_retries=5):
        # kind is "text", "image" or "reread"

        # 1. already saved? then load it (no API call)
        path = self.cache_path(kind, receipt_id, prompt)
        if os.path.exists(path):
            with open(path) as f:
                saved = json.load(f)
            saved["from_cache"] = True
            return saved

        # 2. not saved: ask Gemini
        from google.genai import types
        if image_png is None:
            contents = [prompt]
        else:
            contents = [types.Part.from_bytes(data=image_png, mime_type="image/png"), prompt]
        config = types.GenerateContentConfig(
            response_mime_type="application/json",
            max_output_tokens=8192,
            thinking_config=types.ThinkingConfig(thinking_level=self.thinking_level),
        )

        errors = []
        for attempt in range(max_technical_retries + 1):
            # wait so that we stay under the requests-per-minute limit
            wait = self.min_interval_s - (time.time() - self.last_call_time)
            if wait > 0:
                time.sleep(wait)
            self.last_call_time = time.time()

            start = time.time()
            try:
                response = self.client.models.generate_content(
                    model=self.model_id, contents=contents, config=config)
            except Exception as e:
                message = str(e)
                errors.append(f"attempt {attempt}: {type(e).__name__}: {message[:200]}")
                if self.verbose:
                    print(f"  {receipt_id} {kind}: attempt {attempt} failed: {message[:300]}", flush=True)

                daily_limit = False
                if "PerDay" in message or "per day" in message.lower():
                    daily_limit = True
                if self.stop_on_failure and daily_limit:
                    raise ApiLimitReached(f"daily request limit reached at {receipt_id} {kind}")

                if "429" in message or "RESOURCE_EXHAUSTED" in message:
                    time.sleep(60)      # too many requests: wait for the next minute
                elif "503" in message or "UNAVAILABLE" in message:
                    time.sleep(20)      # Google is busy
                else:
                    time.sleep(2 ** attempt)
                continue

            # the call worked: count tokens and cost
            seconds = time.time() - start
            usage = response.usage_metadata
            tokens_in = usage.prompt_token_count or 0
            tokens_thinking = getattr(usage, "thoughts_token_count", 0) or 0
            tokens_out = (usage.candidates_token_count or 0) + tokens_thinking   # thinking is paid as output
            cost = tokens_in / 1e6 * self.price_in + tokens_out / 1e6 * self.price_out

            result = {"receipt_id": receipt_id, "kind": kind, "model_id": self.model_id,
                      "settings": {"thinking_level": self.thinking_level, "prompt_version": PROMPT_VERSION},
                      "raw": response.text,
                      "tokens_in": tokens_in, "tokens_out": tokens_out, "tokens_thinking": tokens_thinking,
                      "cost_usd": cost, "seconds": round(seconds, 2),
                      "technical_retries": attempt, "technical_errors": errors}
            with open(path, "w") as f:
                json.dump(result, f, indent=1)
            result["from_cache"] = False
            if self.verbose:
                print(f"  {receipt_id} {kind}: {seconds:.1f}s, tokens in/out/thinking "
                      f"{tokens_in}/{tokens_out}/{tokens_thinking}", flush=True)
            return result

        # 3. every attempt failed
        if self.stop_on_failure:
            last_error = ""
            if len(errors) > 0:
                last_error = errors[-1]
            raise ApiLimitReached(f"all attempts failed at {receipt_id} {kind}: {last_error}")
        return {"receipt_id": receipt_id, "kind": kind, "model_id": self.model_id, "raw": None,
                "tokens_in": 0, "tokens_out": 0, "cost_usd": 0.0, "seconds": 0,
                "technical_retries": max_technical_retries, "technical_errors": errors,
                "from_cache": False}


def parse_llm(raw):
    # reads the JSON from Gemini's answer; returns (data, error message)
    if raw is None:
        return None, "no response (technical failure)"
    match = re.search(r"\{.*\}", raw.strip(), re.S)
    if match:
        text = match.group(0)
    else:
        text = raw.strip()
    try:
        return json.loads(text), None
    except Exception as e:
        return None, f"JSON parse error: {e}"


def prepare_for_ocr(pil_image):
    # grayscale, stronger contrast, at least 1600 pixels wide
    from PIL import ImageOps
    img = ImageOps.autocontrast(ImageOps.grayscale(pil_image))
    if img.width < 1600:
        scale = 1600 / img.width
        img = img.resize((1600, int(img.height * scale)))
    return img


def run_ocr_with_conf(pil_image):
    # Tesseract tries three page modes and keeps the longest text,
    # plus Tesseract's own average word confidence (0-100), used by S4
    import pytesseract
    img = prepare_for_ocr(pil_image)
    best = ""
    best_psm = 6
    for psm in (6, 4, 11):
        text = pytesseract.image_to_string(img, config=f"--psm {psm}")
        if len(text.strip()) > len(best.strip()):
            best = text
            best_psm = psm
        if len(best.strip()) > 80:
            break

    data = pytesseract.image_to_data(img, config=f"--psm {best_psm}",
                                     output_type=pytesseract.Output.DICT)
    word_confs = []
    for k in range(len(data["text"])):
        word = data["text"][k]
        conf = float(data["conf"][k])
        if word.strip() != "" and conf >= 0:   # -1 means "not a word"
            word_confs.append(conf)
    if len(word_confs) > 0:
        mean_conf = round(sum(word_confs) / len(word_confs), 1)
    else:
        mean_conf = 0.0
    return best, mean_conf


def process_receipt(receipt_id, image_png, pil_image, llm):
    # OCR + two Gemini readings; S0-S4 all use this same result
    ocr_start = time.time()
    ocr_text, ocr_conf = run_ocr_with_conf(pil_image)
    ocr_seconds = round(time.time() - ocr_start, 2)

    text_call = llm.call("text", receipt_id, PROMPT_TEXT.replace("{ocr}", ocr_text))
    image_call = llm.call("image", receipt_id, PROMPT_IMAGE, image_png=image_png)

    text_answer, text_error = parse_llm(text_call["raw"])
    image_answer, image_error = parse_llm(image_call["raw"])
    parse_errors = []
    if text_error:
        parse_errors.append(text_error)
    if image_error:
        parse_errors.append(image_error)

    return {"receipt_id": receipt_id,
            "ocr_text": ocr_text,
            "calls": [text_call, image_call],
            "parse_errors": parse_errors,
            "text_rec": coerce_record(text_answer),
            "image_rec": coerce_record(image_answer),    # the photo reading is the main one
            "ocr_numbers": sorted(numbers_in_text(ocr_text)),
            "ocr_conf": ocr_conf,
            "ocr_seconds": ocr_seconds}


def refresh_log(log):
    # reads the saved Gemini answers and the saved OCR text again with the current rules
    # (no API call; used after the rules for numbers were improved)
    text_answer, text_error = parse_llm(log["calls"][0]["raw"])
    image_answer, image_error = parse_llm(log["calls"][1]["raw"])
    parse_errors = []
    if text_error:
        parse_errors.append(text_error)
    if image_error:
        parse_errors.append(image_error)
    log["parse_errors"] = parse_errors
    log["text_rec"] = coerce_record(text_answer)
    log["image_rec"] = coerce_record(image_answer)
    log["ocr_numbers"] = sorted(numbers_in_text(log["ocr_text"]))
    return log
