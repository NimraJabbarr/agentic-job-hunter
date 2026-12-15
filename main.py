"""Entry point. Local: `python main.py`. Vercel detects the `app` object here."""
import os

from backend.api import app

__all__ = ["app"]

if __name__ == "__main__":
    import uvicorn

    port = int(os.getenv("PORT", "8000"))
    print(f"\n  Open in browser:  http://localhost:{port}\n")
    uvicorn.run(app, host="127.0.0.1", port=port)
