# archives_ner.py

Finds people, families, corporate bodies, places and topics in OCR text with Gemini or GLiNER2, then builds a spreadsheet for OpenRefine and archivist review. Each entity is matched to an ArchivesSpace agent or subject type. Nothing is written to ArchivesSpace.

```
OCR  →  PII redaction  →  extract  →  review.csv  →  OpenRefine + archivist  →  ArchivesSpace
```

| Engine | Text leaves your computer? | Finds | Cost |
|---|---|---|---|
| `gemini` | Yes, sent to Google | All five types, plus a suggested role | API credit |
| `gliner` | No | People, families, corporate bodies and places | Free |

For a quick list of entities with no review step, use [`extract_entities.py`](README.md#extract_entitiespy) (spaCy).

## 1. Prepare the text

1. **OCR locally** with Tesseract (see [`../ocr`](../ocr/)). The Gemini OCR and handwriting scripts send page images to Google *before* any redaction, so use them only on material already cleared.
2. **Redact the `.txt` files** with [`../pii/presidio_review`](../pii/presidio_review/). By default Presidio also marks names and places for redaction, which would leave nothing to extract, so exclude them:

   ```powershell
   python analyze.py --input "\path\to\texts" --output review.csv --exclude-entities PERSON LOCATION
   ```

   Names stay in the text, so a person still needs to decide whether any are restricted. Then review the CSV and run `anonymize.py` as usual.
3. **Use the redacted copies** as input. One `.txt` per page is simplest. Multi-page Tesseract files are split at page breaks and labeled `file.txt#1`, `file.txt#2`. Subfolders are included.

Entities containing a redaction mark (`<PERSON>`, `****`, a hash or `[REDACTED]`) are dropped. Pages containing an SSN-like number are held back and listed. That is a backstop, not a PII scan.

## 2. Install

```powershell
python -m pip install google-genai pydantic     # Gemini
python -m pip install "gliner2[local]"          # GLiNER2; downloads its model on first use
```

For Gemini, set `GEMINI_API_KEY` as shown in [`../htt`](../htt/README.md#set-up-a-gemini-api-key-once). Use a key from a project with billing on: on the unpaid tier, Google can use your files to improve its products and human reviewers may read them.

## 3. Extract

Write a short `context.txt`: collection title, dates, places, main people and organizations, and record types. Leave out anything restricted, because it is sent with every page.

```powershell
python archives_ner.py extract "\path\to\redacted" --engine gemini --context context.txt --out gemini.jsonl --limit 10
python archives_ner.py extract "\path\to\redacted" --engine gliner --out gliner.jsonl --limit 10
```

Check the results, then remove `--limit`. Rerunning the same command skips finished pages and retries failed ones. If you change the prompt, context or model, use a new `--out` file.

| Option | Meaning | Default |
|---|---|---|
| `input` | Folder of redacted `.txt` files | — |
| `--engine` | `gemini` or `gliner` | — |
| `--out` | Results file (`.jsonl`) | — |
| `--context` | Text file describing the collection (Gemini only) | None |
| `--model` | Use a different model | `gemini-3.8-flash` / `fastino/gliner2.5-base-v1` |
| `--threshold` | GLiNER2 confidence cutoff, 0 to 1 | `0.5` |
| `--limit` | Stop after this many pages | All pages |

An entity is moved to `rejected` in the results file if its name or supporting quote isn't on the page. This catches invented names, not misread or mistyped ones.

## 4. Compare the engines (optional)

Tag a sample of pages by hand in `gold.csv`:

```
page,type,name
box1/letter_001.txt,person,Harriet Cole
box1/letter_001.txt,place,Cedar Falls
box1/letter_002.txt,,
```

Types are `person`, `family`, `corporate_body` and `place`. Type names as they appear on the page. Give a page with no entities one row with type and name blank.

```powershell
python archives_ner.py score gemini.jsonl --gold gold.csv --diffs gemini_diffs.csv
python archives_ner.py score gliner.jsonl --gold gold.csv --diffs gliner_diffs.csv
```

Low **recall** means missed names. Low **precision** means more false ones to weed out. Topics aren't scored.

## 5. Review

```powershell
python archives_ner.py review gemini.jsonl --out review.csv
```

Open `review.csv` in OpenRefine, reconcile `suggested_name`, then fill in the authority columns and `decision`. `possible_same_as` flags names that may be the same person; nothing is merged for you.

| Type | ArchivesSpace record |
|---|---|
| `person` | Agent: person |
| `family` | Agent: family |
| `corporate_body` | Agent: corporate entity |
| `place` | Subject: geographic term |
| `topic` | Subject: topical term |

ArchivesSpace links agents as creator, source or subject. The `roles` column is only a clue: "mentioned" usually means no link is needed.

The results and review files contain names and quotes from the collection. Don't commit them to this repository.
