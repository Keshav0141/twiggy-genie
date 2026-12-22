"""Deploy the app to a Hugging Face Docker Space.

    uv run --with huggingface_hub python scripts/deploy_hf.py

Reads from the environment (or .env):
    HF_TOKEN   a Hugging Face access token with write access
    HF_SPACE   the Space id, e.g. "your-name/twiggy-genie" (created if missing, public)

It uploads only what the image needs (Dockerfile, lockfile, app/, data/) plus a Space README
whose header tells Hugging Face to build the Dockerfile. API keys from .env are stored as
Space secrets, never uploaded as files. Every run is a new commit on the Space, which rebuilds.
"""

import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from huggingface_hub import HfApi

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

SPACE_README = """---
title: Twiggy Genie
emoji: 🍛
colorFrom: yellow
colorTo: red
sdk: docker
app_port: 8000
pinned: false
short_description: Order food from any AI assistant over MCP
---

Live deployment of [Twiggy Genie](https://github.com/Keshav0141/twiggy-genie): commerce API,
remote MCP server at `/mcp` and the Genie web agent. Source, docs and tests are on GitHub.
"""

# Copied as plain settings; secrets go through add_space_secret below.
VARIABLES = ["LLM_PROVIDER", "LLM_MODEL", "LLM_FALLBACK_PROVIDER", "LLM_FALLBACK_MODEL",
             "LLM_PRICE_INPUT_PER_M", "LLM_PRICE_OUTPUT_PER_M", "SIM_STAGE_SECONDS"]
SECRETS = ["GROQ_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY", "OPENAI_API_KEY", "NVIDIA_API_KEY",
           "DATABASE_URL"]


def _value(name: str) -> str:
    v = (os.getenv(name) or "").strip()
    return "" if v.startswith("paste-") else v


def main() -> None:
    token, space = _value("HF_TOKEN"), _value("HF_SPACE")
    if not token or not space:
        sys.exit("Set HF_TOKEN and HF_SPACE (e.g. your-name/twiggy-genie) in .env first.")
    api = HfApi(token=token)

    api.create_repo(space, repo_type="space", space_sdk="docker", private=False, exist_ok=True)
    for name in VARIABLES:
        if _value(name):
            api.add_space_variable(space, name, _value(name))
    for name in SECRETS:
        if _value(name):
            api.add_space_secret(space, name, _value(name))
            print(f"secret set: {name}")

    api.upload_folder(
        repo_id=space,
        repo_type="space",
        folder_path=ROOT,
        allow_patterns=["Dockerfile", ".dockerignore", "pyproject.toml", "uv.lock", ".python-version",
                        "app/**", "data/**"],
        ignore_patterns=["**/__pycache__/**", "**/*.pyc"],
        delete_patterns=["app/**", "data/**"],  # drop files removed from the repo since the last deploy
        commit_message="Deploy from GitHub main",
    )
    api.upload_file(path_or_fileobj=SPACE_README.encode(), path_in_repo="README.md", repo_id=space,
                    repo_type="space", commit_message="Space README")

    host = getattr(api.space_info(space), "host", None) or (
        "https://" + space.replace("/", "-").replace("_", "-").replace(".", "-").lower() + ".hf.space")
    print(f"\nPushed. Building now (a few minutes): https://huggingface.co/spaces/{space}")
    print(f"Live URL once built: {host}")


if __name__ == "__main__":
    main()
