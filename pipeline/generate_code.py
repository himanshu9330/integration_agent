"""Hybrid client integration code generation module."""

import logging
import pprint
import re
from pathlib import Path

from pipeline import llm
from pipeline.models import GenerationOptions, Spec

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PROMPT_PATH = PROJECT_ROOT / "prompts" / "generate_code.txt"
TEMPLATE_PATH = PROJECT_ROOT / "templates" / "client_template.py"
GENERATED_DIR = PROJECT_ROOT / "generated"


def _extract_python_code(raw_text: str) -> str:
    """Clean model output and extract Python code if surrounded by prose."""
    cleaned = llm.clean_output(raw_text)
    if re.search(r"^(?:import |from |\"\"\"|class |def )", cleaned, flags=re.MULTILINE):
        lines = cleaned.splitlines()
        for idx, line in enumerate(lines):
            if re.match(r"^(?:\"\"\"|import |from |class |def )", line.strip()):
                return "\n".join(lines[idx:]).strip()
    return cleaned


def _render_from_template(spec: Spec, options: GenerationOptions) -> str:
    """Inject app-specific Spec and GenerationOptions into the tested client template."""
    template = TEMPLATE_PATH.read_text(encoding="utf-8")
    spec_py = pprint.pformat(spec.model_dump(), indent=4, width=100, sort_dicts=False)
    opts_py = pprint.pformat(options.model_dump(), indent=4, width=100, sort_dicts=False)

    rendered = re.sub(
        r"SPEC_CONFIG: dict\[str, Any\] = \{.*?\n\}\n",
        lambda _m: f"SPEC_CONFIG: dict[str, Any] = {spec_py}\n",
        template,
        count=1,
        flags=re.DOTALL,
    )
    rendered = re.sub(
        r"GENERATION_OPTIONS: dict\[str, Any\] = \{.*?\n\}\n",
        lambda _m: f"GENERATION_OPTIONS: dict[str, Any] = {opts_py}\n",
        rendered,
        count=1,
        flags=re.DOTALL,
    )
    return rendered


def generate_code(spec: Spec, options: GenerationOptions | None = None) -> str:
    """Generate a Python API client using the tested template + optional LLM customization."""
    opts = options or GenerationOptions()
    base_code = _render_from_template(spec, opts)

    extra = (opts.extra_instructions or "").strip()
    if not extra:
        logger.info("Generated client via deterministic hybrid template for %s", spec.app_name or "app")
        return base_code

    system_prompt = PROMPT_PATH.read_text(encoding="utf-8")
    user_prompt = (
        f"Apply the following user instructions to the Python client below while keeping "
        f"all existing auth, pagination, retry, normalization, and safety rules intact.\n\n"
        f"Extra instructions: {extra}\n\n"
        f"Spec:\n{spec.model_dump_json(indent=2)}\n\n"
        f"Client code:\n{base_code}"
    )
    raw = llm.chat(system=system_prompt, user=user_prompt, temperature=0.2, max_tokens=4096)
    return _extract_python_code(raw)


def fix_code(code: str, issues: str) -> str:
    """Ask the LLM to fix only the reported validation issues and return the full file."""
    system_prompt = PROMPT_PATH.read_text(encoding="utf-8")
    user_prompt = (
        f"The generated Python client code failed the following checks:\n"
        f"{issues}\n\n"
        f"Fix ONLY those issues and return the complete updated Python file. "
        f"Return only code, no explanations.\n\n"
        f"Current code:\n{code}"
    )
    raw = llm.chat(system=system_prompt, user=user_prompt, temperature=0.2, max_tokens=4096)
    return _extract_python_code(raw)


def save_code(code: str, app_name: str | None) -> Path:
    """Save generated client code to generated/<app_name>_client.py and return its Path."""
    safe_name = re.sub(r"[^a-z0-9]+", "_", (app_name or "integration").lower()).strip("_")
    if not safe_name:
        safe_name = "integration"
    GENERATED_DIR.mkdir(parents=True, exist_ok=True)
    output_path = GENERATED_DIR / f"{safe_name}_client.py"
    output_path.write_text(code.rstrip() + "\n", encoding="utf-8")
    logger.info("Saved generated client to %s", output_path)
    return output_path
