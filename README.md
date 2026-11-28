# Confidence-based receipt data extraction and validation

Bachelor thesis prototype, Elnur Jabbarov, Riga Technical University (supervisor Prof. I. Eriņš).

The system reads a receipt twice with Gemini (once from the photo, once from the Tesseract OCR text),
checks the result with business rules R1–R4 and decides for every receipt: approve automatically,
re-read the uncertain numbers once, or send it to a human.

Five strategies are compared on the same readings:

| Strategy | How it decides |
|---|---|
| S0 | approves everything (baseline) |
| S1 | approves if the math rules pass |
| S2 | rules + confidence (guessed weights and guessed error chances) |
| S3 | S2 + one re-read of uncertain numbers, with guardrails G1 and G2 |
| S4 | S3, but every number gets three evidence states (confirmed / conflicting or not found / unavailable) and the error chances are counted on calibration data |

## Files

| File | What is inside |
|---|---|
| `rules.py` | numbers (normalisation), the form (schema), math rules R1–R4, evaluator |
| `reading.py` | OCR (Tesseract) and Gemini; every Gemini answer is saved in a cache folder |
| `decisions.py` | confidence, decisions S0–S3, re-read with guardrails G1 and G2 |
| `s4.py` | S4: evidence states, calibration table, S4 decision, results tables |
| `test_pipeline.py` | tests without API (rules, missing fields, duplicates, guardrails, S4 states and calibration) |
| `week2_experiment_fixed.ipynb` | Colab notebook for the week 2 experiment (200 receipts) |
| `week1_prototype.ipynb` | Colab notebook of week 1 (40 receipts, S0–S3, earlier code version) |
| `results/` | result tables of all runs |

## How to run

1. Open `week2_experiment_fixed.ipynb` in Google Colab (File → Upload notebook).
2. Runtime → Run all. Allow Google Drive access and paste your own Gemini API key when asked (a free key can be created at aistudio.google.com).
3. OCR results and Gemini answers are saved in Google Drive (`receipt_thesis_week2`). If the free daily limit (500 requests) is reached, the notebook stops; Run all again the next day continues where it stopped.
4. At the end `week2_outputs_fixed.zip` is downloaded.
5. Tests without API: put the four `.py` files and `test_pipeline.py` in one folder and run `python test_pipeline.py`.

## Experiment setup (week 2)

- Data: 200 receipts from the CORD v2 **training** split (seed 2026), 100 for calibration and 100 for validation. The official test split is not used.
- Model: `gemini-3.5-flash-lite`, free tier. Cost estimate with paid-tier prices $0.30 input / $2.50 output per 1M tokens (checked 2026-11-08).
- The S4 table (error chance per combination of states) is counted on the calibration receipts only and then frozen.
- All Gemini answers are cached, so every strategy uses identical readings and the run can be repeated.

## Results

| File | Content |
|---|---|
| `results/run1_summary.csv` | week 1, run 1 (40 receipts, S0–S3) |
| `results/run2_summary.csv` | week 1, run 2 after OCR and re-read fixes |
| `results/week2_summary_fixed.csv` | week 2, S0–S4 on the 100 validation receipts |
| `results/week2_calibration_table_fixed.csv` | week 2, counted error chances per combination |

## Rules for comparing numbers

- Amounts: dots and commas are thousand separators, except when the amount ends with a dot or comma and exactly 2 digits; these 2 digits are cents (`399.000,00` = 399000, `3,50` = 3.5). This works for rupiah and for currencies with cents.
- Items with price 0 (for example a free plastic bag) are not counted when a reading is compared with the correct answer.

## Known limitations

- An amount with only 1 digit after the separator (`1,5`) is read as 15.
- Dates and phone numbers in the OCR text can look like amounts.
- All weights, error costs and the review cost are assumptions.

No API key is stored in this repository.
