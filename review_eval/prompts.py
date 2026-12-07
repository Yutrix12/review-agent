"""Load prompt files. Each file holds a system prompt, a line `<<<USER>>>`, then a user
template with {{placeholders}}."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

PROMPTS_DIR = Path(__file__).resolve().parent.parent / "prompts"
SEPARATOR = "<<<USER>>>"


@dataclass(frozen=True)
class Prompt:
    name: str
    system: str
    user_template: str
    sha256: str

    def render(self, **values: object) -> str:
        text = self.user_template
        for key, value in values.items():
            text = text.replace("{{" + key + "}}", str(value))
        if "{{" in text:
            raise ValueError(f"prompt {self.name}: unfilled placeholder in {text[text.index('{{'):][:40]!r}")
        return text


def load_prompt(name: str, directory: Path = PROMPTS_DIR) -> Prompt:
    raw = (directory / f"{name}.md").read_text(encoding="utf-8")
    if SEPARATOR not in raw:
        raise ValueError(f"prompt {name}: missing {SEPARATOR} line")
    system, user = raw.split(SEPARATOR, 1)
    return Prompt(
        name=name,
        system=system.strip(),
        user_template=user.strip() + "\n",
        sha256=hashlib.sha256(raw.encode("utf-8")).hexdigest(),
    )
