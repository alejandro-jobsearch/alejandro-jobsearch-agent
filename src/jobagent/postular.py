"""Local application step (human-in-the-loop): tracked Issue → tailored CV .docx → ATS after → Issue/board.

    python -m jobagent.postular fetch   --data-dir D --issue 1 --work work/1
    python -m jobagent.postular build   --data-dir D --work work/1 --plan work/1/plan.yml --out "CV.docx" [--pages]
    python -m jobagent.postular publish --data-dir D --issue 1 --work work/1
    python -m jobagent.postular applied --data-dir D --issue 1 --work work/1     # after the human sends it
    python -m jobagent.postular outcome --data-dir D --issue 1 --stage interview [--date D] [--note "..."]

The writing (which verified achievements to use and how to phrase them for this posting) is done by the
operator — in practice Claude Code following the `postular` skill — into `plan.yml`:

    lang: en
    headline: "..."
    summary: "..."
    roles:                       # keyed by the role title exactly as it appears in the master CV
      Cloud Solutions Architect: ["bullet", "bullet"]
    skills:                      # optional: replace a skills line by its label prefix
      "Cloud & FinOps": "Cloud & FinOps: ..."
    sources: {"Cloud Solutions Architect": ["csa-ai-arch", ...]}   # achievement ids backing each role (audit)
    market: latam                # us-remote | latam | peru | multilateral: what the reader's market expects
    photo: true                  # optional: <master-dir>/Fotos/CV - foto.jpg (or a path), top right of page 1
    eligibility: "..."           # optional: appended to the contact line (citizenship, relocation, contractor)

`build` copies the master CV, swaps only text (formatting, styles and layout are kept), then scores ATS
coverage against the posting's keywords, runs `cvcheck` (unbacked claims, expired certifications, the posting's
title as headline, sentences copied from the posting) and checks the page count with Word when available.
`publish` refuses a CV whose check has errors.
"""
import argparse
import copy
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import docx
import yaml

from jobagent import ats, cvcheck

SUMMARY_HEADINGS = {"PROFESSIONAL SUMMARY", "RESUMEN PROFESIONAL", "PERFIL PROFESIONAL"}
MARKETS = ("us-remote", "latam", "peru", "multilateral")
NO_PHOTO = ("us-remote", "multilateral")     # anti-discrimination norms: a photo can get the CV set aside
PHOTO_WIDTH_CM = 2.0
SECTION_HEADINGS = {"EDUCATION", "EDUCACIÓN", "FORMACIÓN ACADÉMICA", "SKILLS & CERTIFICATIONS",
                    "COMPETENCIAS & CERTIFICACIONES", "WORK EXPERIENCE", "EXPERIENCIA PROFESIONAL", "EXPERIENCIA LABORAL"}


# --- GitHub ------------------------------------------------------------------------------------
def _tracker(data_dir: Path):
    from jobagent.tracker import Tracker

    cfg = yaml.safe_load((data_dir / "config" / "search.yml").read_text(encoding="utf-8"))["tracker"]
    token = os.environ.get("GH_PROJECT_TOKEN") or subprocess.run(
        ["gh", "auth", "token"], capture_output=True, text=True, check=True).stdout.strip()
    repo = os.environ.get("GITHUB_REPOSITORY") or f'{cfg["org"]}/{data_dir.resolve().name}'
    return Tracker(token, repo, cfg["org"], cfg["project_number"])


def fetch(data_dir: Path, issue: int, work: Path) -> dict:
    body = _tracker(data_dir).issue(issue)["body"] or ""
    m = re.search(r"<!-- jobagent-meta: (\{.*?\}) -->", body, re.S)
    if not m:
        sys.exit(f"Issue #{issue} has no jobagent-meta block (created before phase 5?)")
    meta = json.loads(m.group(1))
    d = re.search(r"<summary>Descripción original</summary>\s*(.*?)</details>", body, re.S)
    meta["description"] = d.group(1).strip() if d else ""
    work.mkdir(parents=True, exist_ok=True)
    (work / "job.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"#{issue} {meta['company']} — {meta['title']} · lang={meta['lang']} · score={meta['score']} · "
          f"ATS antes={meta['ats_before']}% · {len(meta['keywords'])} keywords → {work / 'job.json'}")
    return meta


# --- docx --------------------------------------------------------------------------------------
def _set_text(p, text: str) -> None:
    """Replace a paragraph's text keeping the first run's formatting."""
    if not p.runs:
        p.add_run(text)
        return
    p.runs[0].text = text
    for r in p.runs[1:]:
        r._r.getparent().remove(r._r)


def _is_bullet(p) -> bool:
    return p.style.name.startswith("List")


def photo_path(plan: dict, master_dir: Path) -> Path | None:
    v = plan.get("photo")
    if not v:
        return None
    return master_dir / "Fotos" / "CV - foto.jpg" if v is True else Path(v)


def _add_photo(d, path: Path, width_cm: float = PHOTO_WIDTH_CM) -> None:
    """Floating picture at the top right of page 1, anchored to the name; text wraps around it."""
    from docx.oxml import parse_xml
    from docx.oxml.ns import nsdecls, qn
    from docx.shared import Cm

    run = d.paragraphs[0].add_run()
    run.add_picture(str(path), width=Cm(width_cm))
    inline = run._r.find(".//" + qn("wp:inline"))
    ext = inline.find(qn("wp:extent"))
    gap = int(Cm(0.3))
    anchor = parse_xml(
        f'<wp:anchor {nsdecls("wp")} distT="0" distB="0" distL="{gap}" distR="0" simplePos="0" relativeHeight="1"'
        ' behindDoc="0" locked="0" layoutInCell="1" allowOverlap="0">'
        '<wp:simplePos x="0" y="0"/>'
        '<wp:positionH relativeFrom="margin"><wp:align>right</wp:align></wp:positionH>'
        '<wp:positionV relativeFrom="paragraph"><wp:posOffset>0</wp:posOffset></wp:positionV>'
        f'<wp:extent cx="{ext.get("cx")}" cy="{ext.get("cy")}"/>'
        '<wp:effectExtent l="0" t="0" r="0" b="0"/><wp:wrapSquare wrapText="left"/></wp:anchor>')
    for tag in ("wp:docPr", "wp:cNvGraphicFramePr", "a:graphic"):
        el = inline.find(qn(tag))
        if el is not None:
            anchor.append(el)
    inline.getparent().replace(inline, anchor)


def apply_plan(master: Path, plan: dict, out: Path, photo: Path | None = None) -> None:
    d = docx.Document(master)
    ps = d.paragraphs
    if plan.get("headline"):
        _set_text(ps[1], plan["headline"])
    if plan.get("eligibility"):
        _set_text(ps[2], f'{ps[2].text.rstrip()} | {plan["eligibility"].strip()}')
    if plan.get("summary"):
        i = next(i for i, p in enumerate(ps) if p.text.strip().upper() in SUMMARY_HEADINGS)
        _set_text(ps[i + 1], plan["summary"])

    for title, bullets in (plan.get("roles") or {}).items():
        ps = d.paragraphs
        try:
            t = next(i for i, p in enumerate(ps) if p.text.strip() == title and not _is_bullet(p))
        except StopIteration:
            sys.exit(f"role title not found in master CV: {title!r}")
        start = t + 2                                   # title → dates → bullets
        end = start
        while end < len(ps) and _is_bullet(ps[end]):
            end += 1
        existing = ps[start:end]
        if not existing:
            sys.exit(f"no bullets under {title!r} in the master CV")
        template = copy.deepcopy(existing[0]._p)
        for p in existing[len(bullets):]:               # drop extra bullets
            p._p.getparent().remove(p._p)
        anchor = existing[min(len(bullets), len(existing)) - 1]._p
        for p, text in zip(existing, bullets):          # rewrite kept ones
            _set_text(p, text)
        for text in bullets[len(existing):]:            # add missing ones after the last kept bullet
            new = copy.deepcopy(template)
            anchor.addnext(new)
            anchor = new
            from docx.text.paragraph import Paragraph
            _set_text(Paragraph(new, existing[0]._parent), text)

    for prefix, text in (plan.get("skills") or {}).items():
        p = next((p for p in d.paragraphs if p.text.strip().startswith(prefix)), None)
        if p is None:
            sys.exit(f"skills line not found: {prefix!r}")
        _set_text(p, text)
    if photo:
        _add_photo(d, photo)
    out.parent.mkdir(parents=True, exist_ok=True)
    d.save(out)


def docx_text(path: Path) -> str:
    return "\n".join(p.text for p in docx.Document(path).paragraphs)


def page_count(path: Path) -> int | None:
    """Word's own pagination (Windows only); None when Word is not available."""
    if os.name != "nt":
        return None
    ps = ("$w=New-Object -ComObject Word.Application;$w.Visible=$false;"
          f"$d=$w.Documents.Open('{path.resolve()}',$false,$true);$d.ComputeStatistics(2);$d.Close($false);$w.Quit()")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=120)
        return int(r.stdout.strip().splitlines()[-1])
    except Exception:
        return None


def build(data_dir: Path, work: Path, plan_path: Path, out: Path, pages: bool, master_dir: Path) -> dict:
    job = json.loads((work / "job.json").read_text(encoding="utf-8"))
    plan = yaml.safe_load(plan_path.read_text(encoding="utf-8"))
    lang = plan.get("lang") or job["lang"] or "en"
    master = next(master_dir.glob(f"CV - * - {lang.upper()} 20??.docx"))
    photo = photo_path(plan, master_dir)
    apply_plan(master, plan, out, photo if photo and photo.exists() else None)
    text = docx_text(out)
    after, missing = ats.coverage(job["keywords"], text)
    base, _ = ats.coverage(job["keywords"], docx_text(master))
    profile = data_dir / "profile"
    chk = cvcheck.check(plan, text, job,
                        yaml.safe_load((profile / "experience.yml").read_text(encoding="utf-8")),
                        yaml.safe_load((profile / "credentials.yml").read_text(encoding="utf-8"))["certifications"])
    chk["errors"] += market_errors(plan, photo)
    result = {"cv": str(out), "master": master.name, "lang": lang, "ats_master": base, "ats_after": after,
              "ats_before_issue": job["ats_before"], "missing": missing,
              "pages": page_count(out) if pages else None, "check": chk, "sources": plan.get("sources", {})}
    (work / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({k: v for k, v in result.items() if k not in ("sources", "check")}, ensure_ascii=False))
    print(f"espejo: {chk['mirror']}% total, {chk['mirror_top']}% arriba")
    for e in chk["errors"]:
        print(f"ERROR: {e}")
    return result


def market_errors(plan: dict, photo: Path | None) -> list[str]:
    """The plan states its market, and a photo goes only where that market expects one."""
    market = plan.get("market")
    if market not in MARKETS:
        return [f"plan.market must be one of {', '.join(MARKETS)} (got {market!r})"]
    errs = []
    if photo and market in NO_PHOTO:
        errs.append(f"photo on a {market} CV: leave it out (anti-discrimination norms)")
    if photo and not photo.exists():
        errs.append(f"photo not found: {photo}")
    return errs


def publish(data_dir: Path, issue: int, work: Path, deck: str | None) -> None:
    res = json.loads((work / "result.json").read_text(encoding="utf-8"))
    if errors := (res.get("check") or {}).get("errors"):
        sys.exit("el CV no pasa el chequeo; corrige el plan y vuelve a correr build:\n- " + "\n- ".join(errors))
    t = _tracker(data_dir)
    missing = ", ".join(res["missing"]) or "(ninguna)"
    srcs = "\n".join(f"- {role}: {', '.join(ids)}" for role, ids in res["sources"].items()) or "- (no registrado)"
    body = f"""### ✅ CV listo
**ATS:** {res['ats_before_issue']}% → **{res['ats_after']}%** · espejo {res.get('check', {}).get('mirror', '?')}% · páginas: {res['pages'] or '?'} · idioma: {res['lang']}
**Archivo:** `{Path(res['cv']).name}`
{f"**Deck de preparación:** `{deck}`" if deck else ""}

**Keywords que siguen faltando** (no se agregan si no hay experiencia real que las respalde): {missing}

<details><summary>Logros del perfil usados (auditoría)</summary>

{srcs}
</details>"""
    t.comment(issue, body)
    t.set_fields(issue, ATS_despues=res["ats_after"], Status="CV listo")
    print(f"#{issue}: comentario publicado; tablero → CV listo, ATS despues={res['ats_after']}")


def applied(data_dir: Path, issue: int, work: Path, when: str) -> None:
    """After the human sends the application: history entry + board card to Postulada."""
    job = json.loads((work / "job.json").read_text(encoding="utf-8"))
    res_file = work / "result.json"
    res = json.loads(res_file.read_text(encoding="utf-8")) if res_file.exists() else {}
    ats_note = f"; CV {res['lang'].upper()} ATS {res['ats_before_issue']}→{res['ats_after']}" if res else ""
    entry = {"company": job["company"], "role": job["title"],
             "note": f"POSTULADO {when} vía pipeline (Issue #{issue}){ats_note}"}
    path = data_dir / "config" / "applied.yml"
    with path.open("a", encoding="utf-8") as f:
        f.write(yaml.safe_dump([entry], allow_unicode=True, sort_keys=False, width=100000))
    t = _tracker(data_dir)
    t.set_fields(issue, Status="Postulada")
    t.comment(issue, f"📨 Postulada el {when}.")
    print(f"#{issue}: applied.yml actualizado; tablero → Postulada")


# Stages after sending, recorded as data in applied.yml (`status` + `stages`) instead of only in the free-text note,
# so the funnel can be counted (2026-12-13: screenings and tests from BairesDev, AWS and 10Pearls were never noted).
STAGES = {"screening": "Entrevista", "assessment": "Entrevista", "interview": "Entrevista", "offer": "Oferta",
          "rejected": "Cerrada", "no_reply": "Cerrada", "withdrawn": "Cerrada"}


def _blocks(lines: list[str]) -> list[tuple[int, int]]:
    """(start, end) line ranges of each `applied:` entry; comments and other keys stay outside them."""
    out, start, inside = [], None, False
    for i, line in enumerate(lines + ["<end>"]):
        if line.startswith("applied:"):
            inside = True
            continue
        if not inside:
            continue
        top = not line.startswith((" ", "\t")) and line.strip() != ""
        if top and start is not None:
            out.append((start, i))
            start = None
        if line.startswith("- "):
            start = i
        elif top:
            inside = line.startswith("#")
    return out


def record_stage(path: Path, issue: int, stage: str, when: str, note: str = "") -> dict:
    """Set `status` and append to `stages` of the entry whose note names Issue #`issue`. Only that entry is
    rewritten: the rest of the file (comments, quoting) is kept as it is."""
    if stage not in STAGES:
        sys.exit(f"stage must be one of {', '.join(STAGES)}")
    text = path.read_bytes().decode("utf-8")
    nl = "\r\n" if "\r\n" in text else "\n"
    lines = text.split(nl)
    tag = re.compile(rf"(Issue #|\(#|\b#){issue}\b")
    hits = []
    for a, b in _blocks(lines):
        raw = "\n".join(lines[a:b])        # the raw text: an unquoted " #12" would read as a YAML comment
        if tag.search(raw):
            hits.append((a, b, yaml.safe_load(raw)[0], raw))
    sent = [h for h in hits if not re.search(r"note:\s*'?\s*DESCARTAD", h[3])]
    if not sent:
        sys.exit(f"no sent application in applied.yml mentions Issue #{issue}"
                 + (" (only a discarded one)" if hits else ""))
    a, b, entry, _ = sent[-1]
    entry["status"] = stage
    entry.setdefault("stages", []).append({"date": when, "stage": stage, **({"note": note} if note else {})})
    dumped = yaml.safe_dump([entry], allow_unicode=True, sort_keys=False, width=100000).rstrip("\n").split("\n")
    lines[a:b] = dumped
    new = nl.join(lines)
    yaml.safe_load(new)                                   # never leave a file the pipeline cannot read
    path.write_bytes(new.encode("utf-8"))
    return entry


def outcome(data_dir: Path, issue: int, stage: str, when: str, note: str, board: bool = True) -> None:
    entry = record_stage(data_dir / "config" / "applied.yml", issue, stage, when, note)
    print(f"#{issue} {entry['company']}: {stage} ({when})")
    if board:
        t = _tracker(data_dir)
        t.set_fields(issue, Status=STAGES[stage])
        t.comment(issue, f"📍 {stage} el {when}" + (f": {note}" if note else ""))


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("fetch", "build", "publish", "applied", "outcome"):
        s = sub.add_parser(name)
        s.add_argument("--data-dir", required=True, type=Path)
        s.add_argument("--work", required=name != "outcome", type=Path)
        if name == "outcome":
            s.add_argument("--stage", required=True, choices=list(STAGES))
            s.add_argument("--date", default=__import__("datetime").date.today().isoformat())
            s.add_argument("--note", default="")
            s.add_argument("--no-board", action="store_true", help="only applied.yml, leave the board card")
        if name in ("fetch", "publish", "applied", "outcome"):
            s.add_argument("--issue", required=True, type=int)
        if name == "applied":
            s.add_argument("--date", default=__import__("datetime").date.today().isoformat())
        if name == "build":
            s.add_argument("--plan", required=True, type=Path)
            s.add_argument("--out", required=True, type=Path)
            s.add_argument("--master-dir", type=Path, default=Path(os.environ.get("CV_MASTER_DIR", ".")))
            s.add_argument("--pages", action="store_true", help="check page count with Word (Windows)")
        if name == "publish":
            s.add_argument("--deck", help="path of the prep deck, if one was generated")
    a = p.parse_args()
    if a.cmd == "fetch":
        fetch(a.data_dir, a.issue, a.work)
    elif a.cmd == "build":
        build(a.data_dir, a.work, a.plan, a.out, a.pages, a.master_dir)
    elif a.cmd == "publish":
        publish(a.data_dir, a.issue, a.work, a.deck)
    elif a.cmd == "outcome":
        outcome(a.data_dir, a.issue, a.stage, a.date, a.note, board=not a.no_board)
    else:
        applied(a.data_dir, a.issue, a.work, a.date)
    return 0


if __name__ == "__main__":
    sys.exit(main())
