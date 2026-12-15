# Agentic AI Job Hunter

CV upload karein, likhein *"Mujhe Lahore me Internship chahiye"*, aur 4 agents kaam karte hain.

| Agent | Kaam |
|---|---|
| Searcher | Request samajhta hai, live sources search karta hai, duplicates hataata hai, results kam hon to dobara wider search karta hai |
| Matcher | Rules + RAG evidence + Gemini se 0-100 score, matched aur missing skills |
| Writer | Top jobs ke liye alag cover letter, placeholder/length check ke saath |
| Manager | Database mein save, status tracker, summary |

Saath mein: RAG career chatbot, status tracker (saved/applied/interview...), CSV export.

**Stack:** HTML/CSS/JS, Python + FastAPI, LangGraph, Gemini API, Supabase (ya local SQLite), Vercel.

---

## Step by step chalana (Windows)

### Step 1: Python install karein
[python.org](https://www.python.org/downloads/) se **Python 3.12** lein. Install karte waqt **"Add python.exe to PATH"** zaroor tick karein.

### Step 2: Unzip karein
ZIP par right click, **Extract All**, phir `agentic-job-hunter` folder kholein.
(ZIP ke andar se direct run na karein.)

### Step 3: Free keys lein
| Key | Kahan se | Zaroori? |
|---|---|---|
| `GEMINI_API_KEY` | https://aistudio.google.com/apikey | AI ke liye haan |
| `SERPAPI_KEY` | https://serpapi.com (free: 250 searches/month) | Lahore/Google jobs ke liye haan |
| `JSEARCH_API_KEY` | https://openwebninja.com/api/jsearch (free: 200/month) | SerpApi ka alternative |
| `SUPABASE_URL`, `SUPABASE_SECRET_KEY` | https://supabase.com | Local par nahi, Vercel par haan |

### Step 4: Run karein
`run.bat` par double click. Pehli dafa packages install honge aur `.env` Notepad mein khulegi.
Keys `=` ke baad paste karein (bina space/quotes), Save, Notepad band karein.

### Step 5: Browser kholein
http://localhost:8000
`samples/sample_cv.txt` se test karein, phir apni CV lagayein. Band karne ke liye terminal mein `Ctrl+C`.

### Step 6: Keys check karein
```
.venv\Scripts\python.exe check_setup.py
```
Har key ke aage `[OK]` ya `[FAIL]` aayega. **Demo se pehle yeh zaroor chalayein.**

## Mac / Linux
```
unzip agentic-job-hunter.zip
cd agentic-job-hunter
bash run.sh        # pehli dafa .env banegi; keys daalein
bash run.sh        # app start
.venv/bin/python check_setup.py
```

---

## Supabase setup
1. supabase.com par **New project** banayein.
2. **SQL Editor** mein `supabase/schema.sql` ka sara code paste karke **Run**.
3. **Project Settings** se Project URL aur **Secret key** (`sb_secret_...`) copy karke `.env` mein daalein.
4. App restart karein; upar `DB: supabase` nazar aana chahiye.

Secret key sirf server par rahe. Frontend code ya GitHub mein kabhi na daalein.

## Vercel par deploy
1. Pehle Supabase setup karein (Vercel par local database mehfooz nahi rehta).
2. Is extracted folder ke andar `agentic-job-hunter` app folder kholein. Vercel CLI ke commands isi folder se chalayein:
```
cd agentic-job-hunter
npm i -g vercel
vercel login
vercel
```
3. Agar Vercel Git integration se deploy kar rahe hain, dashboard mein **Settings > Build and Deployment > Root Directory** ko `agentic-job-hunter` set karein.
4. Vercel dashboard > Project > **Settings > Environment Variables** mein `.env` wali values add karein.
5. `APP_ACCESS_CODE` zaroor set karein, warna koi bhi aap ki free quota khatam kar sakta hai.
6. Isi app folder se `vercel --prod` chalayein.

---

## Job sources ke bare mein sach
- App LinkedIn/Indeed ko khud **scrape nahi** karta. Woh Google for Jobs ka data SerpApi/JSearch se leta hai, jis mein mukhtalif sites ki postings hoti hain.
- Internet ki **har** posting milne ki guarantee nahi. Sirf Facebook/WhatsApp par lagi jobs nahi aayengi.
- Key ke baghair sirf Remotive aur Jobicy ki **remote** jobs aati hain.
- Apply karne se pehle posting verify karein. Job ke liye kabhi paise na dein.
- Search results 30 minute cache hote hain taake free quota bache.

## Privacy
CV ka text database mein save hota hai aur Gemini ko bheja jata hai (free tier data Google apni products behtar karne ke liye use kar sakta hai). "Mera data delete" button sab hata deta hai.
Har browser ka data alag private token se juda hai. Browser data clear karne par purani list nazar nahi aayegi. Yeh full login system nahi.

## Common errors
| Masla | Hal |
|---|---|
| `python is not recognized` | Python dobara install karein, "Add to PATH" tick |
| `Gemini key missing` | `.env` mein key daal kar app restart karein |
| `[FAIL] Gemini ... HTTP 404/429` | AI Studio mein available model dekh kar `GEMINI_MODELS` badlein; 429 = free limit, kuch der ruk kar |
| Lahore ki jobs nahi | `SERPAPI_KEY` ya `JSEARCH_API_KEY` add karein, `check_setup.py` chalayein |
| `Supabase error 401/404` | Secret key check karein, `schema.sql` run karein |
| Port 8000 busy | `.env` mein `PORT=8010` add karein aur http://localhost:8010 kholein |

## Tests
```
.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.venv\Scripts\python.exe -m pytest -q
```

## Folder structure
```
main.py              entry point
backend/api.py       FastAPI routes
backend/service.py   use-cases
backend/graph.py     LangGraph workflow
backend/agents/      searcher, matcher, writer, manager
backend/rag.py       chunking + retrieval
backend/llm.py       Gemini client (retry + fallback)
backend/job_sources.py  live job providers
backend/db.py        Supabase / SQLite
public/              frontend
supabase/schema.sql  database tables
```
