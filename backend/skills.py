"""Deterministic skill detection. It keeps scoring explainable and works without an LLM."""
from __future__ import annotations

import re

# canonical name -> extra spellings
SKILLS: dict[str, tuple[str, ...]] = {
    "Python": (), "Java": (), "JavaScript": ("js", "es6"), "TypeScript": (), "C++": ("cpp",),
    "C#": ("c sharp",), "PHP": (), "Go": ("golang",), "Kotlin": (), "Swift": (), "Dart": (),
    "HTML": ("html5",), "CSS": ("css3",), "Tailwind": ("tailwindcss", "tailwind css"),
    "Bootstrap": (), "React": ("react.js", "reactjs"), "Next.js": ("nextjs",),
    "Angular": (), "Vue": ("vue.js", "vuejs"), "Node.js": ("nodejs", "node js"),
    "Express": ("express.js", "expressjs"), "Django": (), "Flask": (), "FastAPI": (),
    "Laravel": (), "Spring Boot": ("springboot",), ".NET": ("dotnet", "asp.net"),
    "Flutter": (), "React Native": (), "Android": (), "iOS": (),
    "SQL": (), "MySQL": (), "PostgreSQL": ("postgres",), "MongoDB": (), "Firebase": (),
    "Supabase": (), "Redis": (), "REST API": ("rest apis", "restful", "restful api"),
    "GraphQL": (), "Git": (), "GitHub": (), "Docker": (), "Kubernetes": (), "AWS": (),
    "Azure": (), "GCP": ("google cloud",), "Linux": (), "CI/CD": ("cicd",),
    "Machine Learning": (), "Deep Learning": (), "NLP": ("natural language processing",),
    "Computer Vision": (), "TensorFlow": (), "PyTorch": (), "scikit-learn": ("sklearn",),
    "Pandas": (), "NumPy": (), "Data Analysis": ("data analytics",), "Power BI": ("powerbi",),
    "Tableau": (), "Excel": ("ms excel", "microsoft excel"), "LangChain": (), "LangGraph": (),
    "CrewAI": (), "LLM": ("llms", "large language models"), "RAG": (),
    "Generative AI": ("genai", "gen ai"), "Prompt Engineering": (), "Figma": (),
    "UI/UX": ("ui ux", "ux design", "ui design"), "WordPress": (), "SEO": (),
    "Digital Marketing": (), "Content Writing": (), "Graphic Design": (),
    "Photoshop": (), "Illustrator": (), "Communication": ("communication skills",),
    "Accounting": (), "Sales": (), "Customer Service": ("customer support",),
    "Project Management": (), "Agile": ("scrum",), "Testing": ("qa", "quality assurance"),
    "Selenium": (), "Cybersecurity": ("cyber security",), "Networking": (),
    "AutoCAD": (), "MATLAB": (),
}

# These words are also ordinary English, so match them case-sensitively.
CASE_SENSITIVE = {"Go", "Excel", "Swift", "Express", "Sales", "RAG", "Dart"}


def _pattern(term: str, case_sensitive: bool) -> re.Pattern:
    return re.compile(rf"(?<![A-Za-z0-9+#.]){re.escape(term)}(?![A-Za-z0-9+#])",
                      0 if case_sensitive else re.I)


PATTERNS = {
    name: [_pattern(name, name in CASE_SENSITIVE)] + [_pattern(a, False) for a in aliases]
    for name, aliases in SKILLS.items()
}


def find_skills(text: str) -> list[str]:
    return [name for name, patterns in PATTERNS.items() if any(p.search(text) for p in patterns)]
