"""Publish only timing traces and bounded diagnostics from the synthetic browser suite."""
import json
from pathlib import Path
import re
import shutil
from zipfile import ZipFile, ZIP_DEFLATED


def timeline(data):
    # Even without snapshots, raw events can contain fill values, cookies and signed URLs.
    # Rebuild the viewer's action sequence without payloads, resource references or free text.
    fields = {"type", "version", "origin", "browserName", "playwrightVersion", "platform",
              "wallTime", "monotonicTime", "sdkLanguage", "callId", "parentId", "startTime",
              "endTime", "class", "method"}
    for line in data.splitlines():
        event = json.loads(line)
        kind = event["type"]
        if kind not in ("context-options", "before", "after"):
            continue
        clean = {k: v for k, v in event.items() if k in fields and isinstance(v, (str, int, float))}
        if kind == "context-options":
            clean["options"] = {}
        if kind == "before":
            clean["params"] = {}
            clean["stack"] = [
                {"file": "review.spec.ts", "line": frame["line"], "column": frame.get("column", 0)}
                for frame in event.get("stack", []) if frame["file"].endswith("review.spec.ts")
            ]
        if event.get("error"):
            clean["error"] = {"name": "Error", "message": "Action failed. See error-context.md."}
        yield json.dumps(clean) + "\n"


def context(raw):
    # Raw Playwright Markdown includes source, request details and input values.
    lines = ["# Browser failure", "See the screenshot and action timeline for this case."]
    for label, pattern in (
        ("Test location", r"[\w-]+\.spec\.ts:\d+:\d+"),
        ("Failing line", r"(?m)^>\s*(\d+)\s*\|"),
        ("Assertion", r"expect\(\w+\)\.\w+"),
        ("Timeout", r"Timeout:\s*(\d+ms)"),
        ("Page", r'data-page="(\d+)"'),
        ("Detail", r'data-detail="(sharp)"'),
    ):
        match = re.search(pattern, raw)
        if match:
            lines.append(f"- {label} — {match.group(1) if match.groups() else match.group()}")
    return "\n\n".join(lines) + "\n"


def prepare(results, target):
    for case in results.glob("*/"):
        if not case.is_dir():
            continue
        output = target / case.name
        output.mkdir(parents=True, exist_ok=True)
        # This suite uses only generated documents and test accounts. The login and
        # verification forms use password inputs, which are masked in browser pixels.
        for image in case.glob("test-failed-*.png"):
            shutil.copyfile(image, output / image.name)
        for report in case.glob("error-context*.md"):
            (output / report.name).write_text(context(report.read_text(encoding="utf8")), encoding="utf8")
        if (case / "trace.zip").exists():
            with ZipFile(case / "trace.zip") as source, ZipFile(output / "trace.zip", "w", ZIP_DEFLATED) as dest:
                for name in source.namelist():
                    if re.fullmatch(r"(?:test|\d+-trace)\.trace", name):
                        dest.writestr(name, "".join(timeline(source.read(name))))


if __name__ == "__main__":
    prepare(Path("frontend/test-results"), Path("playwright-diagnostics"))
