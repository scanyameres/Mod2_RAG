"""Document templates: read from templates.toml in the project root (no Streamlit code).

A template is the list of sections of a typical document (a permit request, a budget
proposal ...). The chat agent fetches one with the get_document_template tool (agent.py) and
writes the document itself with write_document; templates hold no content, only structure.

Public: Template, load_templates(), template_list(), outline().
"""

import re
import tomllib
from dataclasses import dataclass, field

from scanya_ae_afa_updated0209_2_5 import settings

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
    # Language code -> name in that language (hash=False: a dict cannot be hashed).
    names: dict[str, str] = field(default_factory=dict, hash=False, compare=False)

    def label(self, language: str) -> str:
        """The name in `language`, or the English name if there is no translation."""
        return self.names.get(language, self.name)


def load_templates() -> list[Template]:
    """Return the templates from templates.toml, in file order.

    Raises:
        ValueError: if an id is invalid or used twice, or a template has no sections.
    """
    with open(settings.TEMPLATES_FILE, "rb") as file:
        entries = tomllib.load(file).get("template", [])
    templates = [
        Template(
            entry["id"],
            entry["name"],
            entry.get("use_when", ""),
            tuple(Section(section["title"], section.get("notes", "")) for section in entry.get("sections", [])),
            entry.get("names", {}),
        )
        for entry in entries
    ]
    seen = set()
    for template in templates:
        if not _ID_PATTERN.fullmatch(template.id):
            raise ValueError(f"Invalid template id '{template.id}': use lowercase letters, digits and '_' only.")
        if template.id in seen:
            raise ValueError(f"Template id '{template.id}' is defined twice.")
        if not template.sections:
            raise ValueError(f"Template '{template.id}' has no sections.")
        seen.add(template.id)
    return templates


def template_list(templates: list[Template]) -> str:
    """One line per template, '- id: name. Use when ...', for the model."""
    return "\n".join(f"- {template.id}: {template.name}. Use when: {template.use_when}" for template in templates)


def outline(template: Template) -> str:
    """The template as text for the model: its name, then each section with its notes."""
    lines = [f"Template: {template.name}", "", "Sections, in this order:"]
    for number, section in enumerate(template.sections, start=1):
        lines.append(f"{number}. {section.title}: {section.notes}" if section.notes else f"{number}. {section.title}")
    return "\n".join(lines)
