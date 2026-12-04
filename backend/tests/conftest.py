"""Test-wide setup: tests must never call a real LLM, even if a developer's .env has a key.

Environment variables take priority over the .env file in pydantic-settings, so these
override whatever is in backend/.env for the whole test run.
"""

import os

os.environ["WIKIPULSE_LLM_PROVIDER"] = "none"
os.environ["WIKIPULSE_GEMINI_API_KEY"] = ""
