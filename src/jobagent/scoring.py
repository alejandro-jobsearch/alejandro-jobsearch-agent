"""LLM match scoring against the candidate's rubric (one call per posting, JSON out)."""
import json
import logging
from typing import Literal

from openai import APIStatusError
from pydantic import BaseModel, Field, ValidationError, field_validator

from jobagent.llm import client, fall_back, model
from jobagent.models import Job

log = logging.getLogger(__name__)

DIMENSIONS = ("seniority", "domain", "industry", "operator_vendor", "geo", "compensation")
OPEN_REMOTE = ("peru_ok", "latam")


class Keyword(BaseModel):
    term: str
    importance: Literal["must", "nice"]
    aliases: list[str] = []


class LLMScore(BaseModel):
    dims: dict[str, int] = Field(description="0-100 per dimension")
    requires_operator_leadership: bool
    internal_bank_role: bool = False    # owns a domain's technology INSIDE a bank/insurer (criteria §8)
    lane: Literal["A", "B", "C", "D", "none"]
    remote_eligibility: Literal["not_remote", "peru_ok", "latam", "unclear", "restricted"] = "not_remote"
    # on site outside Peru (criteria §4, 2026-11-14): only leadership roles, never without visa sponsorship
    relocation: Literal["none", "offered", "unclear", "no_sponsorship"] = "none"
    lang: Literal["en", "es"]
    english_work: Literal["yes", "no", "unspecified"]
    seniority_real: str
    gaps: list[str]
    summary: str
    keywords: list[Keyword]
    temporary: bool = False             # fixed-term / replacement / project contract (criteria §7)
    hard_exclusion: bool = False        # any other hard exclusion from criteria §7 applies
    exclusion_reason: str = ""

    @field_validator("lang", mode="before")
    @classmethod
    def _lang(cls, v):
        """Picks the master CV: Spanish postings get the ES one, any other language (e.g. "pt") the EN one."""
        return "es" if str(v).strip().lower().startswith("es") else "en"


SYSTEM = """You are a strict recruiter-side evaluator. Score ONE job posting for ONE candidate using the
candidate's criteria document below. Be conservative: over-estimating fit is the main failure mode.

=== CANDIDATE CRITERIA ===
{criteria}
=== END CRITERIA ===

Return ONLY a JSON object with exactly these keys:
- "dims": object with integer 0-100 scores for {dims}
  (seniority = level fit; domain = AI/cloud/architecture/governance fit; industry; operator_vendor = apply the
  anti-false-positive rule; geo = location/modality fit; compensation = 100 if the top of the published range
  meets the floor that applies (payroll or remote contractor), 60 if pay is not published, 0 if entirely below)
- "requires_operator_leadership": true if the posting requires having LED technology INSIDE a financial institution
- "internal_bank_role": true if the employer is a bank, insurer, caja or financial group (or a headhunter/staffing
  firm placing someone embedded in one) AND the role owns technology from the inside: a business domain's tech
  roadmap, demand or portfolio, squads/tribes/chapters, or the bank's own platforms (e.g. Business Technology Lead,
  IT Team Leader, Product Owner/Tribe Lead, domain or technology architect, Subgerente/Jefe de TI). Vendor-side
  experience serving banks does not make a candidate competitive for these. false for roles at vendors,
  consultancies, hyperscalers or fintech product companies
- "lane": "A" | "B" | "C" | "D" | "none" (lanes from the criteria)
- "remote_eligibility": "not_remote" if on-site or hybrid; "peru_ok" if fully remote and open to Peru (Peru
  named, or worldwide/anywhere); "latam" if fully remote for Latin America or the Americas; "restricted" if
  remote but limited to other countries or regions (US only, work authorization elsewhere, EU/UK/APAC only,
  time-zone overlap impossible from Peru); "unclear" if remote and the posting does not say who can apply
- "relocation": "none" if the job is in Peru or fully remote; otherwise (on site or hybrid in another country)
  "offered" if it states relocation support or visa sponsorship, "no_sponsorship" if it rules sponsorship out
  or requires existing work authorization there, "unclear" if it says neither. Apply the criteria's
  relocation rules (leadership level only) to "hard_exclusion" and "geo"
- "lang": "es" if the posting is written in Spanish, otherwise "en"
- "english_work": "yes" | "no" | "unspecified" (English as day-to-day working language)
- "temporary": true if the job is temporary or fixed-term (e.g. "temporal", "por X meses", "reemplazo",
  "suplencia", "licencia", "por proyecto", interim/contract-to-end); false for permanent or not stated.
  An open-ended contractor engagement is NOT temporary
- "hard_exclusion": true if ANY hard exclusion listed in the criteria applies (e.g. a mandatory certification
  the candidate does not hold as current, a role centered on a technology or specialty the criteria exclude).
  Set it whenever your summary would conclude the posting must be discarded, regardless of the numeric scores
- "exclusion_reason": one short phrase naming the exclusion that applies, or "" when hard_exclusion is false
- "seniority_real": one short phrase with the REAL level after reading the duties (not the title)
- "gaps": list of concrete requirements the candidate does not evidence (short phrases, max 6)
- "summary": 2 sentences, in Spanish, on why it fits or not
- "keywords": 8-20 ATS keywords from the posting: {{"term", "importance": "must"|"nice", "aliases": [synonyms or
  translations a recruiter would accept, incl. English/Spanish variants]}}. Each term is 1-3 words, the way an
  ATS parser would index it ("TOGAF", "data governance", "AWS", "arquitectura empresarial"), never a sentence.
  Skills, tools, certifications, methodologies, domain terms. No soft skills, no job title, no company name."""


UNVERIFIED = ("The board labels this remote anywhere, but the company's own posting does not confirm it: "
              "treat who can apply as not stated unless the description says so.")


def _user(j: Job) -> str:
    return json.dumps({"company": j.company, "title": j.title, "location": j.location, "source": j.source,
                       "salary": [j.salary_min, j.salary_max, j.currency] if j.salary_min else None,
                       **({"location_note": UNVERIFIED} if j.region_unverified else {}),
                       "description": j.description[:12000]}, ensure_ascii=False)


def _json_body(text: str) -> str:
    """Some models wrap JSON in ```json fences even in json_object mode: keep the outermost {...}."""
    start, end = text.find("{"), text.rfind("}")
    return text[start:end + 1] if start != -1 and end > start else text


def _apply_remote_rule(s: LLMScore) -> LLMScore:
    """A job the candidate cannot legally take is a hard exclusion, whatever its numeric scores: remote limited
    to another region, or on site abroad without visa sponsorship."""
    if s.remote_eligibility == "restricted" and not s.hard_exclusion:
        s.hard_exclusion = True
        s.exclusion_reason = s.exclusion_reason or "Remoto restringido a otra región"
    if s.relocation == "no_sponsorship" and not s.hard_exclusion:
        s.hard_exclusion = True
        s.exclusion_reason = s.exclusion_reason or "Reubicación sin patrocinio de visa"
    return s


def _apply_board_rule(s: LLMScore, j: Job) -> LLMScore:
    """A board's "anywhere" label the company did not confirm never counts as open to Peru (2026-11-22: WWR
    "Anywhere in the World" was US- or Europe-only at the source 3 times out of 3)."""
    if j.region_unverified and s.remote_eligibility == "peru_ok":
        s.remote_eligibility = "unclear"
    return s


def score(j: Job, criteria: str) -> LLMScore:
    msgs = [{"role": "system", "content": SYSTEM.format(criteria=criteria, dims=", ".join(DIMENSIONS))},
            {"role": "user", "content": _user(j)}]
    last = None
    for attempt in range(2):
        try:
            r = client().chat.completions.create(model=model(), messages=msgs, max_tokens=6000,
                                                 response_format={"type": "json_object"}, temperature=0.2)
        except APIStatusError as e:
            if not fall_back(e):
                raise
            r = client().chat.completions.create(model=model(), messages=msgs, max_tokens=6000,
                                                 response_format={"type": "json_object"}, temperature=0.2)
        try:
            s = LLMScore.model_validate_json(_json_body(r.choices[0].message.content or ""))
            return _apply_board_rule(_apply_remote_rule(s), j)
        except ValidationError as e:
            last = e
            log.warning("invalid JSON for %s (attempt %d): %s", j.url, attempt + 1, e.errors()[:2])
    raise last


def weighted(dims: dict[str, int], weights: dict[str, float], operator_cap: bool, cap: int) -> int:
    total = sum(weights[d] * dims.get(d, 0) for d in weights) / sum(weights.values())
    return round(min(total, cap) if operator_cap else total)


def total(s: LLMScore, cfg: dict) -> int:
    """Weighted score for a posting. `cfg.lane_weights` applies only when the role is confirmed open to the
    candidate: an unclear remote role keeps the default weights."""
    lane = cfg.get("lane_weights", {}).get(s.lane) if s.remote_eligibility in OPEN_REMOTE else None
    return weighted(s.dims, lane or cfg["weights"], s.requires_operator_leadership or s.internal_bank_role,
                    cfg["operator_cap"])


def band(score: int) -> str:
    return "90+" if score >= 90 else "75-89" if score >= 75 else "60-74" if score >= 60 else "<60"
