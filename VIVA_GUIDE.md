# Demo aur Viva Guide

## 3 minute demo
1. `check_setup.py` demo se pehle chalayein (venue ke internet par).
2. App kholein, upar ke status tags dikhayein.
3. CV upload: extracted skills aur RAG chunks dikhayein.
4. "Mujhe Lahore me Internship chahiye": 4 agent cards aur live log dikhayein.
5. Aik job: score, matched/missing skills, Apply link, cover letter.
6. Status "applied" karein, CSV download karein.
7. Chat: "Mujhe kya seekhna chahiye?"

Backup: demo ki screen recording pehle bana kar rakhein.

## Sir ke sawal
**LangGraph kyun, CrewAI kyun nahi?**
Workflow ka order fixed hai aur aik condition hai (results kam hon to dobara search). LangGraph ka state graph is par seedha control deta hai.

**Agentic kya hai is mein?**
Planner natural language se search plan banata hai, Searcher nateeja dekh kar khud dobara search ka faisla chalata hai, Writer apna output check karta hai. Imandari se: yeh controlled workflow hai, poori tarah autonomous agent nahi. "Agents" graph ke specialised nodes hain.

**RAG kahan hai?**
CV ke chunks banate hain, Gemini embeddings nikalte hain, har job ke liye cosine similarity se sab se related hisse chunte hain. Matcher, Writer aur Chatbot wahi use karte hain.

**Vector database kyun nahi?**
Aik CV mein chand chunks hote hain; Python mein cosine kaafi hai. Bare scale par Supabase pgvector lagayenge.

**Score kaise banta hai?**
Rules: skills (max 50), title (20), location (15), job type (15), senior role par student ko penalty.
Gemini available ho to final = 40% rules + 60% AI.

**Hallucination kaise rokte hain?**
Writer ko sirf CV evidence se likhne ki hidayat, placeholder aur length validation, aur user ko facts check karne ka note. Yeh khatra kam karta hai, khatam nahi.

**Gemini down ho to?**
Retry, phir doosra model, phir rule-based score aur template letter. App rukti nahi.

**Security?**
Keys sirf server par, har query owner se filter, Supabase RLS on, XSS se bachne ke liye textContent, CSV formula injection guard, job text ko untrusted maana jata hai.

**Limitations / future work?**
Proper login (Supabase Auth), distributed rate limit, scheduled hunts, pgvector, match quality ki evaluation.

## Zaroori
Code ki `graph.py`, `matcher.py` aur `rag.py` khud parh kar samjhein, sir wahin se poochenge.
