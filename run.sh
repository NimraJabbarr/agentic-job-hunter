#!/usr/bin/env bash
set -e
cd "$(dirname "$0")"
[ -x .venv/bin/python ] || python3 -m venv .venv
.venv/bin/python -m pip install -q -r requirements.txt
if [ ! -f .env ]; then
  cp .env.example .env
  echo ".env ban gayi: keys paste karein, phir dobara 'bash run.sh' chalayein."
  exit 0
fi
.venv/bin/python main.py
