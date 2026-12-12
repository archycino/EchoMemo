"""Write a fictional memory corpus and questions for local benchmark runs."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

from benchmark_support import MODULES
from echomemo.markdown import parse_markdown
from echomemo.modules import ModuleRegistry


def write_fixture(root: Path) -> None:
    root.mkdir(parents=True)
    modules = ModuleRegistry.load(MODULES)
    entries, cases = [], []

    def note(path, identifier, title, body, metadata=""):
        target = root / "staged" / path
        target.parent.mkdir(parents=True, exist_ok=True)
        raw = f"---\nid: {identifier}\ntitle: {title}\n{metadata}---\n{body}\n".encode("utf-8")
        document = parse_markdown(raw, path, modules)
        target.write_bytes(raw)
        entries.append({
            "target_path": path, "target_id": identifier, "layer": document.layer, "group": document.group,
            "pinned": False if document.pinned == "false" else document.pinned, "topics": list(document.topics),
            "file_sha256": sha256(raw).hexdigest(), "body_sha256": sha256(document.body_bytes).hexdigest(),
        })

    note("00_Topics/Observatory.md", "observatory", "Aurora Observatory", "Fictional night-shift runbook.",
         "group: Science\npinned: core\n")
    note("00_Topics/Archive.md", "archive", "Amber Archive", "Records of the fictional Amber expedition.")
    items = (
        ("Prism", "saffron"), ("Lantern", "ivory"), ("Orbit", "crimson"), ("Zephyr", "amethyst"),
        ("Telescope", "cobalt"), ("Anemometer", "copper"), ("Meridian", "jade"), ("Compass", "turquoise"),
        ("Refractor", "ochre"), ("Spectrometer", "violet"), ("Heliograph", "silver"), ("Sextant", "indigo"),
        ("Quadrant", "cerulean"), ("Barometer", "bronze"), ("Chronometer", "coral"), ("Antenna", "viridian"),
        ("Seismograph", "maroon"), ("Radiometer", "teal"),
    )
    for number, (label, color) in enumerate(items, start=1):
        identifier = f"instrument_{number:02d}"
        folder = "03_Journal" if number == 1 else "02_Notes"
        topic = "observatory" if number % 2 else "archive"
        note(f"{folder}/{label}.md", identifier, f"{label} calibration",
             f"The calibration tag color is {color}.", f"topics: [{topic}]\ndate: 2025-01-10\n")
        cases.append({
            "id": f"Q{number:02d}", "category": "single evidence",
            "request": {"queries": [label]}, "question": f"What color is the {label} calibration tag?",
            "gold": [{"ids": [identifier], "facts": [[color]]}],
        })
    cases.extend((
        {"id": "Q19", "category": "multiple evidence", "request": {"queries": ["Prism", "Lantern"]},
         "question": "What colors are the Prism and Lantern tags?", "gold": [cases[0]["gold"][0], cases[1]["gold"][0]]},
        {"id": "Q20", "category": "unanswerable", "request": {"queries": ["unnamedzqx01"]},
         "question": "What is the tag color for unnamedzqx01?", "gold": [], "absence": "No record for that instrument."},
    ))

    for filename, value in (
        ("manifest.json", {"entries": entries}),
        ("questions.json", {"format_version": 1, "now": "2025-01-11T09:00:00+00:00", "host": "example",
                            "host_prompt": "Answer from the supplied evidence or abstain. Cite evidence IDs.", "cases": cases}),
    ):
        (root / filename).write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="New destination directory for the corpus and questions")
    write_fixture(parser.parse_args().output)
