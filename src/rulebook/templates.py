"""Document templates, read from templates.toml in the project root.

A template is the list of sections of a typical document (a permit request, a budget
proposal ...). The agent fetches one with the get_document_template tool (agent.py) and writes
the document itself with write_document; templates hold no content, only structure.
"""

import re
import tomllib
from dataclasses import dataclass, field

from rulebook import settings

_ID_PATTERN = re.compile(r"[a-z0-9_]+")


@dataclass(frozen=True)
class Section:
    """One section of a template: its heading and what goes in it."""

    title: str
    notes: str = ""


@dataclass(frozen=True)
class Template:
    """One document template, as defined in templates.toml."""

    id: str
    name: str
    use_when: str
    sections: tuple[Section, ...]
    names: dict[str, str] = field(default_factory=dict, hash=False, compare=False)  # lang → name

    def label(self, lang: str) -> str:
        """The name in `lang`, or the English name if there is no translation."""
        return self.names.get(lang, self.name)


def load() -> list[Template]:
    """The templates of templates.toml, in file order.

    Raises ValueError if an id is invalid or used twice, or a template has no sections.
    """
    with open(settings.TEMPLATES_FILE, "rb") as file:
        entries = tomllib.load(file).get("template", [])
    found = [
        Template(
            entry["id"],
            entry["name"],
            entry.get("use_when", ""),
            tuple(Section(s["title"], s.get("notes", "")) for s in entry.get("sections", [])),
            entry.get("names", {}),
        )
        for entry in entries
    ]
    seen = set()
    for template in found:
        if not _ID_PATTERN.fullmatch(template.id):
            raise ValueError(f"Invalid template id '{template.id}': use lowercase letters, digits and '_' only.")
        if template.id in seen:
            raise ValueError(f"Template id '{template.id}' is defined twice.")
        if not template.sections:
            raise ValueError(f"Template '{template.id}' has no sections.")
        seen.add(template.id)
    return found


def catalogue(found: list[Template]) -> str:
    """One line per template, '- id: name. Use when ...', for the model."""
    return "\n".join(f"- {t.id}: {t.name}. Use when: {t.use_when}" for t in found)


def outline(template: Template) -> str:
    """The template as text for the model: its name, then each section with its notes."""
    lines = [f"Template: {template.name}", "", "Sections, in this order:"]
    for number, section in enumerate(template.sections, start=1):
        lines.append(f"{number}. {section.title}: {section.notes}" if section.notes else f"{number}. {section.title}")
    return "\n".join(lines)
