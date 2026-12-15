from datetime import date

from jobagent import ats, scoring
from jobagent.models import Job, ScoredJob
from jobagent.prefilter import Prefilter

CV = "Led enterprise architecture (TOGAF 9) and data governance programs; defined technology roadmaps."


def test_ats_exact_alias_and_token_match():
    kws = [
        {"term": "TOGAF", "importance": "must"},
        {"term": "gobierno de datos", "importance": "must", "aliases": ["data governance"]},
        {"term": "roadmap tecnológico", "importance": "nice", "aliases": ["technology roadmap"]},
        {"term": "Kafka", "importance": "nice"},
    ]
    pct, missing = ats.coverage(kws, CV)
    assert missing == ["Kafka"]
    assert pct == round(100 * 5 / 6)


def test_ats_single_word_needs_exact_match():
    assert ats.coverage([{"term": "AWS", "importance": "must"}], "Worked with AWSome teams")[0] == 0


def test_weighted_score_and_operator_cap():
    w = {"seniority": 25, "domain": 25, "industry": 20, "operator_vendor": 15, "geo": 10, "compensation": 5}
    dims = dict.fromkeys(w, 90)
    assert scoring.weighted(dims, w, operator_cap=False, cap=70) == 90
    assert scoring.weighted(dims, w, operator_cap=True, cap=70) == 70
    assert scoring.band(75) == "75-89" and scoring.band(59) == "<60"


def test_fenced_json_is_unwrapped():
    assert scoring._json_body('```json\n{"a": 1}\n```') == '{"a": 1}'


def test_prefilter_title_domain_geo():
    pf = Prefilter({
        "title_include": [r"\b(head|gerente|architect)"],
        "title_exclude": [r"\bjunior\b"],
        "title_domain": [r"\b(ai|ti|architect)"],
        "geo_keep": ["peru|lima"],
        "geo_drop": ["."],
    })
    mk = lambda t, loc="Lima, Peru": Job(source="x", company="c", title=t, location=loc, url=t)
    assert pf(mk("Head of AI"))
    assert not pf(mk("Gerente de Recursos Humanos"))      # no domain word
    assert not pf(mk("Junior Architect"))                 # excluded
    assert not pf(mk("Head of AI", "Mexico City"))        # geography
    assert pf(mk("Head of AI", ""))                       # unknown location kept


def test_prefilter_relocation_only_leadership_with_sponsorship():
    pf = Prefilter({
        "title_include": [r"\b(head|director|manager|architect)"],
        "title_exclude": [r"\bjunior\b"],
        "title_domain": [r"\b(ai|data|architect)"],
        "geo_keep": ["peru|lima"],
        "geo_drop": ["."],
        "eligibility_drop": [r"(must|required to) (be )?(based |located )?in (the )?(united states|us)"],
        "relocation": {"title": [r"\b(head|director)\b"], "places": [r"mexico|new york|madrid"],
                       "sponsorship_drop": [r"no (visa )?sponsorship|not (able to )?sponsor"]},
    })
    mk = lambda t, loc, d="": Job(source="x", company="c", title=t, location=loc, url=t + loc, description=d)
    assert pf(mk("Director of Data", "Mexico City"))
    assert pf(mk("Head of AI", "New York, NY", "Must be based in the United States."))  # on site is the point
    assert not pf(mk("Head of AI", "New York, NY", "We do not offer visa sponsorship; no visa sponsorship."))
    assert not pf(mk("Data Architect", "Madrid"))          # not leadership: no relocation
    assert not pf(mk("Director of Data", "Tokyo"))         # not a relocation country
    assert not pf.relocation(mk("Head of AI", "Lima, Peru"))


def test_relocation_without_sponsorship_is_hard_exclusion():
    from jobagent.scoring import LLMScore, _apply_remote_rule
    base = dict(dims={}, requires_operator_leadership=False, lane="none", lang="en", english_work="yes",
                seniority_real="Director", gaps=[], summary="", keywords=[])
    s = _apply_remote_rule(LLMScore(**base, relocation="no_sponsorship"))
    assert s.hard_exclusion and "patrocinio" in s.exclusion_reason
    assert not _apply_remote_rule(LLMScore(**base, relocation="offered")).hard_exclusion


def test_tracker_select_threshold_and_watch_word_boundary():
    from jobagent.models import ScoredJob
    from jobagent.tracker import select

    mk = lambda company, score: ScoredJob(job=Job(source="x", company=company, title="t", url=company), score=score)
    cfg = {"min_score": 75, "watch_min": 60, "watch_companies": ["EY", "Globant"]}
    picked = select([mk("Acme", 80), mk("Globant", 70), mk("Keystone", 70), mk("EY Peru", 65), mk("Foo", 50)], cfg)
    assert [(s.job.company, w) for s, w in picked] == [("Acme", False), ("Globant", True), ("EY Peru", True)]


def test_tracker_select_watch_titles():
    from jobagent.models import ScoredJob
    from jobagent.tracker import select

    mk = lambda title, score: ScoredJob(job=Job(source="x", company="Acme", title=title, url=title), score=score)
    cfg = {"min_score": 75, "watch_min": 60, "watch_titles": [r"\b(jefe|gerente)\b.{0,40}\b(transformacion|tecnologia)"]}
    picked = select([mk("Jefe de Transformación Digital", 65), mk("Gerente de Tecnología", 74),
                     mk("Jefe de Tecnología", 59), mk("Data Lead", 70)], cfg)
    assert [(s.job.title, w) for s, w in picked] == [("Gerente de Tecnología", True),
                                                     ("Jefe de Transformación Digital", True)]


def test_prefilter_job_type_and_company_blocklist():
    pf = Prefilter({"title_include": ["head"], "title_exclude": [r"\btemporal\b"], "geo_keep": ["lima"],
                    "job_type_exclude": ["temporary", "internship"], "company_exclude": [r"\bnovacomp\b"]})
    mk = lambda **kw: Job(source="x", company=kw.pop("company", "Acme"), title=kw.pop("title", "Head of AI"),
                          location="Lima", url="u", **kw)
    assert pf(mk(job_type="fulltime"))
    assert pf(mk(job_type="fulltime, temporary"))          # mixed: keep
    assert not pf(mk(job_type="temporary"))
    assert not pf(mk(title="Head of AI (temporal)"))
    assert not pf(mk(company="Novacomp"))


def test_linkedin_company_parse_and_local_consultancy():
    from jobagent import linkedin

    page = ('<div data-test-id="about-us__size"><dt>Company size</dt><dd class="x">\n 501-1,000 employees\n</dd></div>'
            '<div data-test-id="about-us__industry"><dt>Industry</dt><dd>IT Services and IT Consulting</dd></div>'
            '{"addressCountry":"CR"}')
    info = linkedin.parse_company(page)
    assert info == {"size": "501-1,000 employees", "max_employees": 1000, "industry": "IT Services and IT Consulting",
                    "hq": None, "country": "CR"}
    cfg = {"industries": "IT Services|Consulting|Staffing", "countries": ["PE", "CO", "CR"], "max_employees": 5000,
           "tiny_employees": 200}
    assert linkedin.parse_company(page.replace("1,000", "1.000"))["max_employees"] == 1000   # es.linkedin
    assert linkedin.local_consultancy(info, cfg)                                     # regional body shop
    assert not linkedin.local_consultancy({**info, "country": "US"}, cfg)            # US consultancy, mid-size
    assert linkedin.local_consultancy({**info, "country": "US", "max_employees": 200}, cfg)   # tiny anywhere
    assert not linkedin.local_consultancy({**info, "max_employees": 10001}, cfg)     # Globant-size
    assert not linkedin.local_consultancy({**info, "industry": "Financial Services"}, cfg)
    assert not linkedin.local_consultancy(None, cfg)


def test_job_url_from_issue_body():
    from jobagent.tracker import job_url

    assert job_url('**[T](https://a/1)** x\n<!-- jobagent-meta: {"url": "https://li/2"} -->') == "https://li/2"
    assert job_url("**[T](https://a/1)** x") == "https://a/1"
    assert job_url("no link") is None


def test_select_skips_temporary():
    from jobagent.models import ScoredJob
    from jobagent.tracker import select

    s = ScoredJob(job=Job(source="x", company="Acme", title="t", url="u"), score=90, llm={"temporary": True})
    assert select([s], {"min_score": 75, "watch_min": 60}) == []


def test_select_skips_hard_exclusion_even_for_watched_company():
    from jobagent.models import ScoredJob
    from jobagent.tracker import select

    cfg = {"min_score": 75, "watch_min": 60, "watch_companies": ["Indra"]}
    excl = ScoredJob(job=Job(source="x", company="Indra", title="t", url="u"), score=64,
                     llm={"hard_exclusion": True, "exclusion_reason": "rol centrado en Azure"})
    high = ScoredJob(job=Job(source="x", company="Acme", title="t", url="u2"), score=90,
                     llm={"hard_exclusion": True})
    ok = ScoredJob(job=Job(source="x", company="Indra", title="t", url="u3"), score=64,
                   llm={"hard_exclusion": False})
    assert select([excl, high, ok], cfg) == [(ok, True)]


def test_llmscore_hard_exclusion_defaults():
    from jobagent.scoring import SYSTEM, LLMScore

    base = {"dims": {}, "requires_operator_leadership": False, "lane": "none", "lang": "es",
            "english_work": "unspecified", "seniority_real": "x", "gaps": [], "summary": "s", "keywords": []}
    m = LLMScore.model_validate(base)
    assert m.hard_exclusion is False and m.exclusion_reason == ""
    m = LLMScore.model_validate({**base, "hard_exclusion": True, "exclusion_reason": "cert vencida"})
    assert m.hard_exclusion and m.exclusion_reason == "cert vencida"
    assert '"hard_exclusion"' in SYSTEM and '"exclusion_reason"' in SYSTEM


def test_hirehive_pages_and_parses(monkeypatch):
    from jobagent.sources import boards

    pages = {
        "https://acme.hirehive.com/api/v1/jobs": {"jobs": [{
            "title": "Arquitecto de Tecnología", "location": "Lima", "country": {"name": "Peru"},
            "description": {"html": "<p>Azure</p><li>APIs</li>"}, "publishedDate": "1789765753",
            "hostedUrl": "https://acme.hirehive.com/a"}], "nextPage": "https://acme.hirehive.com/api/v1/jobs?skip=1"},
        "https://acme.hirehive.com/api/v1/jobs?skip=1": {"jobs": [{
            "title": "CTO", "location": None, "country": None, "description": None, "publishedDate": None,
            "hostedUrl": "https://acme.hirehive.com/b"}], "nextPage": None},
    }

    class R:
        def __init__(self, d): self.d = d
        def raise_for_status(self): pass
        def json(self): return self.d

    monkeypatch.setattr(boards.httpx, "get", lambda url, **kw: R(pages[url]))
    a, b = boards.hirehive("acme", "Acme")
    assert (a.location, a.description, str(a.date_posted)) == ("Lima, Peru", "Azure\n- APIs", "2026-09-18")
    assert (b.title, b.location, b.date_posted) == ("CTO", "", None)


def test_ats_mirror_finds_copied_runs():
    jd = "Liderar la gestión y priorización de la demanda tecnológica según valor, capacidad y recursos disponibles."
    cv = "Priorizo la demanda tecnológica según valor, capacidad y recursos disponibles para clientes telco."
    pct, runs = ats.mirror(cv, jd)
    assert runs == ["la demanda tecnologica segun valor capacidad y recursos disponibles"]
    assert pct == round(100 * 9 / 13)
    assert ats.mirror("Defined cloud reference architectures.", jd)[0] == 0


def test_cvcheck_blocks_mirrored_cv():
    from jobagent import cvcheck

    experience = {
        "forbidden_claims": [{"pattern": r"\b(1[0-9]|[6-9]) (anos|years)\b[^.\d]{0,80}financ", "why": "~5.5 años"}],
        "roles": [{"title": {"en": "Cloud Solutions Architect", "es": "Arquitecto de Soluciones Cloud"},
                   "forbid": [{"pattern": r"\b(banca|seguros)\b", "why": "solo telco"}]}],
    }
    creds = [{"name": "Scrum Master Certified (SMC)", "status": "expired", "expires": "2024-01-05",
              "cv_aliases": ["Scrum Master"]},
             {"name": "AWS Certified Cloud Practitioner", "status": "expired", "expires": "2024-10-25"}]
    plan = {"headline": "Digital Domain Lead | Estrategia Tecnológica",
            "summary": "11 años liderando iniciativas en entornos financieros.",
            "roles": {"Arquitecto de Soluciones Cloud": ["Portafolio con foco en banca y seguros."]}}
    text = "\n".join([plan["headline"], plan["summary"], *plan["roles"]["Arquitecto de Soluciones Cloud"],
                      "Certificaciones: Scrum Master, AWS Certified Cloud Practitioner (2021–2024)."])
    errors = cvcheck.check(plan, text, {"title": "Digital Domain Lead", "description": ""},
                           experience, creds)["errors"]
    assert len(errors) == 4
    assert [e.split(":")[0] for e in errors] == ["titular usa el cargo de la vacante («Digital Domain Lead») como si fuera propio",
                                                 "certificación vencida sin años", "CV", "Arquitecto de Soluciones Cloud"]


def test_cvcheck_headline_allows_held_title():
    from jobagent import cvcheck

    assert cvcheck.headline("Arquitecto de Soluciones Cloud | IA", "Arquitecto de Soluciones Cloud",
                            ["Arquitecto de Soluciones Cloud"]) == []
    assert cvcheck.headline("Enterprise AI & Cloud Architecture Leader", "Digital Domain Lead", []) == []


def test_company_pause_needs_two_failures_and_respects_referrals(tmp_path):
    from jobagent.state import Context

    ctx = Context(data_dir=tmp_path, criteria="", cv={}, applied=[
        {"company": "Acme Bank", "role": "A", "note": "SIN RESPUESTA — cerrada"},
        {"company": "Acme Bank", "role": "B", "note": "RECHAZADA 2026-10-26"},
        {"company": "Globex Capital", "role": "C", "note": "RECHAZADA"},
        {"company": "Globex Capital", "role": "D", "note": "POSTULADO"},
    ])
    mk = lambda c: Job(source="x", company=c, title="t", url=c)
    assert "solo con referido" in ctx.paused(mk("Acme Bank"), 2, [])
    assert ctx.paused(mk("Acme Bank"), 2, ["Acme Bank"]) is None
    assert ctx.paused(mk("Globex Capital"), 2, []) is None
    assert ctx.paused(mk("Globex"), 1, []) is None          # group name is not the subsidiary


def test_llmscore_internal_bank_role_defaults_false():
    s = scoring.LLMScore.model_validate({"dims": {}, "requires_operator_leadership": False, "lane": "none",
                                         "lang": "es", "english_work": "no", "seniority_real": "", "gaps": [],
                                         "summary": "", "keywords": []})
    assert s.internal_bank_role is False


BUMERAN_JOBS = """<?xml version="1.0" encoding="utf-8"?><urlset>
  <url><loc>https://www.bumeran.com.pe/empleos/gerente-de-tienda-cusco-promart-1118500001.html</loc></url>
  <url><loc>https://www.bumeran.com.pe/empleos/arquitecto-a-de-soluciones-de-datos-e-inteligencia-artificial-sector-banca-1118454966.html</loc></url>
  <url><loc>https://www.bumeran.com.pe/empleos/arquitecto-de-datos-senior-azure-indra-peru-1118499000.html</loc></url>
  <url><loc>https://www.bumeran.com.pe/empleos/sub-gerente-de-ti-adecco-peru-s.a.-1118499500.html</loc></url>
</urlset>"""
BUMERAN_COMPANIES = """<urlset>
  <url><loc>https://www.bumeran.com.pe/perfiles/empresa_indra_1.html</loc></url>
  <url><loc>https://www.bumeran.com.pe/perfiles/empresa_indra-peru_2.html</loc></url>
  <url><loc>https://www.bumeran.com.pe/perfiles/empresa_promart_3.html</loc></url>
  <url><loc>https://www.bumeran.com.pe/perfiles/empresa_adecco-peru-s.a._4.html</loc></url>
</urlset>"""


def test_bumeran_sitemap_parse_splits_company_newest_first():
    from jobagent.sources import bumeran

    jobs = bumeran.parse(BUMERAN_JOBS, bumeran.companies(BUMERAN_COMPANIES))
    assert [(j.company, j.title) for j in jobs] == [
        ("Promart", "Gerente de tienda cusco"),
        ("Adecco Peru S.A.", "Sub gerente de ti"),
        ("Indra Peru", "Arquitecto de datos senior azure"),   # longest company slug wins over "indra"
        ("", "Arquitecto a de soluciones de datos e inteligencia artificial sector banca"),  # confidential
    ]
    assert jobs[3].url.endswith("-sector-banca-1118454966.html")
    assert all(j.source == "bumeran" and j.location == "Perú" and j.description for j in jobs)


def test_bumeran_term_match_stems_gender_and_keeps_acronyms_whole():
    from jobagent.sources.bumeran import matches

    terms = ["Gerente de TI", "Arquitecto de Soluciones de Datos", "IA"]
    assert matches("Arquitecto a de soluciones de datos e inteligencia artificial", terms) == terms[1]
    assert matches("Arquitecta de soluciones de datos", terms) == terms[1]
    assert matches("Sub gerente de ti", terms) == terms[0]
    assert matches("Gerente de tienda cusco", terms) is None        # "ti" is not "tienda"
    assert matches("Tech lead de banca digital ia", terms) == "IA"
    assert matches("Ingeniero de datos", terms) is None


def test_bumeran_term_match_is_a_phrase_not_a_bag_of_words():
    from jobagent.sources.bumeran import matches

    terms = ["Gerente de Tecnología", "Arquitecto de Datos", "Gerente de TI", "Arquitecto de Soluciones"]
    assert matches("Gerente de negocios canal tecnologia equipos moviles", terms) is None   # words apart
    assert matches("Gestor de proyectos de migracion de datos arquitecturas distribuidas", terms) is None
    assert matches("Gerente de proyectos ti product manager", terms) is None
    assert matches("Gerente de tecnologias de informacion", terms) == terms[0]              # plural folded
    assert matches("Arquitecto senior de soluciones on premise aws", terms) == terms[3]      # seniority filler
    assert matches("Arquitecta de datos", terms) == terms[1]


def test_bumeran_parse_knows_recruiters_and_extra_companies():
    from jobagent.sources import bumeran

    xml = """<urlset>
  <url><loc>https://www.bumeran.com.pe/empleos/arquitecto-de-soluciones-experis-peru-1118000003.html</loc></url>
  <url><loc>https://www.bumeran.com.pe/empleos/ia-business-specialist-senior-adecco-bcp-1118000002.html</loc></url>
  <url><loc>https://www.bumeran.com.pe/empleos/data-architect-acme-labs-1118000001.html</loc></url>
</urlset>"""
    jobs = bumeran.parse(xml, ["acme-labs"])
    assert [(j.company, j.title) for j in jobs] == [
        ("Experis Peru", "Arquitecto de soluciones"),
        ("Adecco Bcp", "Ia business specialist senior"),     # "adecco-bcp" wins over "bcp"
        ("Acme Labs", "Data architect")]


def test_bumeran_search_filters_caps_and_keeps_only_new_ids(monkeypatch):
    from jobagent.sources import bumeran

    xml = {bumeran.JOBS_SITEMAP: BUMERAN_JOBS, bumeran.COMPANIES_SITEMAP: BUMERAN_COMPANIES}
    monkeypatch.setattr(bumeran, "_get", lambda url: xml[url])
    terms = ["Gerente de TI", "Arquitecto de Datos", "Arquitecto de Soluciones de Datos"]
    got, last_id = bumeran.search(terms, keep=lambda j: "senior" not in j.title)
    assert [(j.title, j.search_term) for j in got] == [
        ("Sub gerente de ti", "Gerente de TI"),
        ("Arquitecto a de soluciones de datos e inteligencia artificial sector banca",
         "Arquitecto de Soluciones de Datos")]
    assert last_id == 1118500001                              # highest id in the sitemap, matched or not
    assert len(bumeran.search(terms, max_jobs=1)[0]) == 1
    got, _ = bumeran.search(terms, after_id=1118499000)
    assert [j.title for j in got] == ["Sub gerente de ti"]
    assert bumeran.search(terms, after_id=1118600000) == ([], 1118600000)   # watermark never goes back


def test_title_only_postings_skip_scoring_and_go_to_triage():
    from jobagent import graph
    from jobagent.sources import bumeran

    bum = ScoredJob(job=Job(source="bumeran", company="Indra Peru", title="Arquitecto de datos",
                            url="https://www.bumeran.com.pe/empleos/x-1.html", description=bumeran.NO_DESCRIPTION))
    li = ScoredJob(job=Job(source="linkedin", company="Acme", title="CTO", url="https://x/2", description="desc"))
    sends = graph.fan_out({"candidates": [bum, li], "options": {}, "config": {}, "ctx": None})
    assert [s.arg["item"].job.source for s in sends if s.node == "score_one"] == ["linkedin"]
    assert [i.band for i in sends[-1].arg["items"]] == ["triage"]


BUMERAN_TEXT = """Jefe de TI Mina - noviembre 2026 | Bumeran Perú

# Jefe de TI Mina

## Publicado hace 10 minutos

## Lima, Lima, Peru

### Descripción del puesto

Liderar el área de tecnología de la organización, su presupuesto, el equipo y los proveedores, con foco en continuidad
operativa, gobierno de TI y la implementación de la plataforma cloud corporativa.

- Remoto
- Tecnologia / Sistemas

Publicado el 03/11/2026

Ingresa tu sueldo bruto pretendido y calculamos un aproximado

Empresa de 11 a 50 empleados"""


def test_bumeran_details_reads_the_posting_and_drops_the_page_tail():
    from jobagent.sources import bumeran

    d = bumeran.details(BUMERAN_TEXT)
    assert d["date_posted"] == date(2026, 11, 3) and d["location"] == "Lima, Lima, Peru" and d["remote"] is True
    assert "gobierno de TI" in d["description"] and "empleados" not in d["description"]
    assert bumeran.details("Just a moment... Enable JavaScript and cookies to continue") == {}
    assert bumeran.details("### Descripción del puesto\n\ncorto") == {}


def test_bumeran_enrich_keeps_title_only_what_the_index_lacks(monkeypatch):
    import httpx
    from jobagent.sources import bumeran

    jobs = [Job(source="bumeran", company="", title=t, url=f"https://www.bumeran.com.pe/empleos/{t}-1.html",
                description=bumeran.NO_DESCRIPTION) for t in ("a", "b")]
    assert bumeran.enrich(jobs, None) is jobs and bumeran.enrich([], "key") == []

    sent = {}
    def post(url, headers, json, timeout):
        sent.update(url=url, headers=headers, json=json)
        return httpx.Response(200, json={"results": [{"url": jobs[0].url, "text": BUMERAN_TEXT}]},
                              request=httpx.Request("POST", url))
    monkeypatch.setattr(bumeran.httpx, "post", post)
    got = bumeran.enrich(jobs, "key")
    assert sent["headers"] == {"x-api-key": "key"} and sent["json"]["urls"] == [j.url for j in jobs]
    assert "gobierno de TI" in got[0].description and got[1].description == bumeran.NO_DESCRIPTION

    def down(*a, **k):
        raise httpx.ConnectError("down")
    monkeypatch.setattr(bumeran.httpx, "post", down)
    assert bumeran.enrich(jobs, "key") is jobs


def test_intake_link_prefills_the_bumeran_form():
    from urllib.parse import parse_qs, urlparse

    from jobagent.tracker import intake_link

    j = Job(source="bumeran", company="Indra Peru", title="Arquitecto de datos",
            url="https://www.bumeran.com.pe/empleos/x-1.html")
    u = urlparse(intake_link("org/data", j))
    q = parse_qs(u.query)
    assert u.path == "/org/data/issues/new" and q["template"] == ["bumeran-intake.yml"]
    assert q["title"] == ["[Bumeran Intake] Arquitecto de datos"] and q["cargo"] == ["Arquitecto de datos"]
    assert q["url"] == [j.url] and q["company"] == ["Indra Peru"]


def test_source_bumeran_is_optional_and_never_raises(monkeypatch):
    from jobagent import graph

    assert graph.source_bumeran({"config": {}, "options": {}}) == {"raw": []}
    cfg = {"bumeran": {"extra_terms": ["IA"]}, "jobspy": {"terms": ["CTO"]}, "prefilter": {
        "title_include": ["."], "title_exclude": ["^$"], "geo_keep": ["."]}}
    assert graph.source_bumeran({"config": cfg, "options": {"skip": ["bumeran"]}}) == {"raw": []}
    seen = {}

    def boom(terms, keep, max_jobs, after_id, companies):
        seen["terms"] = terms
        raise RuntimeError("403")
    monkeypatch.setattr(graph.bumeran, "search", boom)
    assert graph.source_bumeran({"config": cfg, "options": {}}) == {"raw": []}
    assert seen["terms"] == ["CTO", "IA"]


def _score(**kw):
    from jobagent.scoring import LLMScore

    base = {"dims": {"industry": 30, "domain": 80}, "requires_operator_leadership": False, "lane": "D", "lang": "en",
            "english_work": "yes", "seniority_real": "x", "gaps": [], "summary": "s", "keywords": []}
    return LLMScore.model_validate({**base, **kw})


def test_lane_weights_need_a_confirmed_open_remote_role():
    cfg = {"weights": {"industry": 50, "domain": 50}, "operator_cap": 70,
           "lane_weights": {"D": {"industry": 0, "domain": 100}}}
    assert scoring.total(_score(remote_eligibility="peru_ok"), cfg) == 80
    assert scoring.total(_score(remote_eligibility="latam"), cfg) == 80
    assert scoring.total(_score(remote_eligibility="unclear"), cfg) == 55
    assert scoring.total(_score(lane="A", remote_eligibility="peru_ok"), cfg) == 55
    capped = _score(remote_eligibility="peru_ok", internal_bank_role=True, dims={"industry": 0, "domain": 100})
    assert scoring.total(capped, cfg) == 70


def test_restricted_remote_is_a_hard_exclusion():
    s = scoring._apply_remote_rule(_score(remote_eligibility="restricted"))
    assert s.hard_exclusion and s.exclusion_reason
    assert not scoring._apply_remote_rule(_score(remote_eligibility="peru_ok")).hard_exclusion


def test_prefilter_eligibility_only_outside_local_market():
    pf = Prefilter({"title_include": ["architect"], "title_exclude": ["junior"], "geo_keep": ["peru", "worldwide"],
                    "geo_drop": ["."], "geo_local": ["peru"],
                    "eligibility_drop": [r"authorized to work in the (us|united states)"]})
    text = "You must be authorized to work in the United States."
    def mk(loc, desc):
        return Job(source="x", company="c", title="AI Architect", url="u", location=loc, description=desc)
    assert not pf(mk("Worldwide", text))
    assert pf(mk("Worldwide", "Hire anywhere"))
    assert pf(mk("Peru", text))          # published for Peru: the LLM decides


def test_jobspy_location_can_search_a_subset_of_terms(monkeypatch):
    import sys
    import types

    from jobagent.sources import jobspy_src

    calls = []

    class Empty:
        def __len__(self):
            return 0

        def to_dict(self, _):
            return []

    def scrape(**kw):
        calls.append((kw["search_term"], kw["location"]))
        return Empty()

    monkeypatch.setitem(sys.modules, "jobspy", types.SimpleNamespace(scrape_jobs=scrape))
    monkeypatch.setattr(jobspy_src.time, "sleep", lambda _: None)
    jobspy_src.search(["a", "b"], [{"name": "Lima"}, {"name": "Peru", "remote": True, "terms": ["b"]}],
                      ["linkedin"], 24, 5)
    assert calls == [("a", "Lima"), ("b", "Lima"), ("b", "Peru")]


def test_jobspy_time_budget_stops_and_rotates(monkeypatch):
    import datetime as dt
    import sys
    import types

    from jobagent.sources import jobspy_src

    calls, clock = [], iter([0, 0, 30, 61 * 60, 99 * 60])

    class Empty:
        def __len__(self):
            return 0

        def to_dict(self, _):
            return []

    def scrape(**kw):
        calls.append(kw["search_term"])
        return Empty()

    class Day(dt.date):
        @classmethod
        def today(cls):
            return dt.date.fromordinal(739001)  # odd ordinal: starts halfway

    monkeypatch.setitem(sys.modules, "jobspy", types.SimpleNamespace(scrape_jobs=scrape))
    monkeypatch.setattr(jobspy_src.time, "sleep", lambda _: None)
    monkeypatch.setattr(jobspy_src.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(jobspy_src.dt, "date", Day)
    jobspy_src.search(["a", "b", "c", "d"], [{"name": "Lima"}], ["linkedin"], 24, 5, max_minutes=60)
    assert calls == ["c", "d"]  # rotated to start at "c"; the budget stops it before "a"


def test_jobspy_reads_job_pages_only_for_kept_postings(monkeypatch):
    import sys
    import types

    from jobagent.sources import jobspy_src

    flags, read = [], []

    class Rows:
        def __init__(self, rows):
            self.rows = rows

        def __len__(self):
            return len(self.rows)

        def to_dict(self, _):
            return self.rows

    def row(i, title):
        return {"site": "linkedin", "title": title, "company": "X", "location": "Lima, Peru",
                "job_url": f"https://www.linkedin.com/jobs/view/{i}", "description": None}

    def scrape(**kw):
        flags.append(kw["linkedin_fetch_description"])
        return Rows([row(1, "Head of AI"), row(2, "Store Clerk"), row(1, "Head of AI")])

    def details(job_id):
        read.append(job_id)
        return {"description": "full text", "job_type": None, "compensation": None}

    monkeypatch.setitem(sys.modules, "jobspy", types.SimpleNamespace(scrape_jobs=scrape))
    monkeypatch.setattr(jobspy_src.time, "sleep", lambda _: None)
    jobs = jobspy_src.search(["a", "b"], [{"name": "Lima"}], ["linkedin"], 50, 5,
                             keep=lambda j: "Head" in j.title, details=details)
    assert flags == [False, False]           # search pages only
    assert read == ["1"]                     # one job page, once per run, only for the kept title
    assert [j.description for j in jobs] == ["full text", "", "full text"] * 2


class _Resp:
    def __init__(self, payload=None, content=b""):
        self.payload, self.content = payload, content

    def raise_for_status(self):
        pass

    def json(self):
        return self.payload


def test_himalayas_drops_other_time_zones_and_dedupes(monkeypatch):
    from jobagent.sources import remote

    jobs = [{"title": "AI Architect", "companyName": "Acme", "guid": "g1", "locationRestrictions": [],
             "timezoneRestrictions": [-5, -4], "description": "<p>Agents</p>", "pubDate": 1793000000,
             "minSalary": 80000, "maxSalary": 90000, "currency": "USD"},
            {"title": "AI Architect", "companyName": "Far", "guid": "g2", "locationRestrictions": ["Peru"],
             "timezoneRestrictions": [8, 9], "description": "x", "pubDate": 1793000000}]
    monkeypatch.setattr(remote.httpx, "get", lambda *a, **k: _Resp({"jobs": jobs}))
    monkeypatch.setattr(remote.time, "sleep", lambda _: None)
    got = remote.himalayas(["a", "b"], "Peru", -5)
    assert [j.url for j in got] == ["g1"]
    assert got[0].location == "Worldwide" and got[0].description == "Agents" and got[0].salary_max == 90000


def test_weworkremotely_splits_company_and_title(monkeypatch):
    from jobagent.sources import remote

    rss = (b"<rss><channel><item><title>Acme: Head of AI</title><region>Anywhere in the World</region>"
           b"<link>https://wwr/1</link><pubDate>Tue, 03 Nov 2026 10:00:00 +0000</pubDate>"
           b"<description>&lt;p&gt;Lead&lt;/p&gt;</description></item></channel></rss>")
    monkeypatch.setattr(remote.httpx, "get", lambda *a, **k: _Resp(content=rss))
    j = remote.weworkremotely()[0]
    assert (j.company, j.title, j.location, j.description) == ("Acme", "Head of AI", "Anywhere in the World", "Lead")
    assert j.date_posted == date(2026, 11, 3)


def test_getonboard_keeps_fully_remote_and_listed_country(monkeypatch):
    from jobagent.sources import remote

    def row(i, modality, countries):
        return {"id": i, "links": {"public_url": f"https://gob/{i}"}, "attributes": {
            "title": "Head of Data", "remote": True, "remote_modality": modality, "countries": countries,
            "published_at": 1793000000, "functions": "<p>Lead</p>", "max_salary": 7000, "min_salary": 6000,
            "company": {"data": {"attributes": {"name": "Acme"}}}}}

    data = [row("a", "fully_remote", ["Remote"]), row("b", "remote_local", ["Chile"]), row("c", "remote_local", ["Perú"])]
    monkeypatch.setattr(remote.httpx, "get", lambda *a, **k: _Resp({"data": data}))
    monkeypatch.setattr(remote.time, "sleep", lambda _: None)
    got = remote.getonboard(["x"], "per[uú]")
    assert [j.url for j in got] == ["https://gob/a", "https://gob/c"]
    assert got[0].location == "Remote - Latin America" and got[0].salary_max == 7000 and got[0].currency == "USD"


def test_remote_search_isolates_a_failing_source(monkeypatch):
    from jobagent.sources import remote

    def boom():
        raise RuntimeError("blocked")

    old = Job(source="x", company="c", title="t", url="u", date_posted=date(2020, 1, 1))
    new = Job(source="x", company="c", title="t", url="v", date_posted=date.today())
    monkeypatch.setattr(remote, "weworkremotely", boom)
    monkeypatch.setattr(remote, "himalayas", lambda *a: [old, new])
    got = remote.search({"terms": ["a"], "sources": ["weworkremotely", "himalayas"]})
    assert [j.url for j in got] == ["v"]


def test_geo_block_beats_geo_keep():
    pf = Prefilter({"title_include": ["architect"], "title_exclude": ["junior"], "geo_keep": ["peru"], "geo_drop": ["."],
                    "geo_block": [r"\busca\b"]})
    def mk(loc):
        return Job(source="x", company="c", title="AI Architect", url="u", location=loc)
    assert not pf(mk("Usca, La Libertad, Peru"))    # LinkedIn's reading of the "USCA" region
    assert pf(mk("Lima, Peru"))


# --- regional roles, relaunched searches, web search ---------------------------------------------------------
def _rescue_cfg():
    return {"title_include": ["director"], "title_exclude": ["junior"], "geo_keep": ["peru"], "geo_drop": ["."],
            "geo_block": [r"\busca\b"], "geo_rescue_places": ["colombia|mexico"],
            "geo_rescue_text": ["ubicaci[oó]n flexible", r"remot[oa][^.\n]{0,60}latam"]}


def test_regional_role_is_rescued_only_with_the_text_and_the_place():
    pf = Prefilter(_rescue_cfg())
    job = lambda loc, d: Job(source="linkedin", company="Acme", title="Director IA", location=loc, url="u", description=d)
    assert pf.geo_ok(job("Medellín, Colombia", "Latinoamérica | Ubicación flexible en países de la región"))
    assert pf.geo_ok(job("Mexico City, Mexico", "Trabajo remoto para todo LATAM"))
    assert not pf.geo_ok(job("Medellín, Colombia", "Presencial en nuestra sede principal"))
    assert not pf.geo_ok(job("Madrid, Spain", "Ubicación flexible"))


def test_rescue_is_off_without_config():
    cfg = {k: v for k, v in _rescue_cfg().items() if not k.startswith("geo_rescue")}
    j = Job(source="linkedin", company="Acme", title="Director IA", location="Bogotá, Colombia", url="u",
            description="Ubicación flexible")
    assert not Prefilter(cfg).geo_ok(j)


def _ctx(applied):
    from pathlib import Path

    from jobagent.state import Context
    return Context(data_dir=Path("."), criteria="", cv={}, applied=applied)


def test_failed_application_does_not_block_a_new_posting():
    j = Job(source="linkedin", company="Acme", title="Head of AI", url="u")
    same, others = _ctx([{"company": "Acme", "role": "Head of AI", "note": "SIN RESPUESTA, cerrada"}]).applied_match(j)
    assert same is None and others[0].startswith("posible relanzamiento")
    same, _ = _ctx([{"company": "Acme", "role": "Head of AI", "note": "POSTULADO 2026-11-01"}]).applied_match(j)
    assert same


def test_exa_split_title():
    from jobagent.sources.exa import split_title
    u = "https://www.remotefront.com/remote-jobs/x"
    assert split_title("Remote Head of AI Platforms at Tenpo | RemoteFront", u) == ("Head of AI Platforms", "Tenpo")
    assert split_title("[Hiring] Head of Artificial Intelligence @Casa Principal", u) == (
        "Head of Artificial Intelligence", "Casa Principal")
    assert split_title("AI Governance Lead at Keyrus - Colombia Remote", u) == ("AI Governance Lead", "Keyrus")
    assert split_title("Jefe/a de Plataformas de IA - Tenpo", "https://tenpo.teamtailor.com/jobs/1") == (
        "Jefe/a de Plataformas de IA", "Tenpo")
    assert split_title("Director de Datos - Medellín, Colombia", "https://careers.wtwco.com/jobs/x") == (
        "Director de Datos - Medellín, Colombia", "Wtwco")
    assert split_title("Senior Lead", "https://jobs.lever.co/acme-corp/1") == ("Senior Lead", "Acme Corp")
    assert split_title("AI Governance Principal en Blackbaud | Remotos LATAM", u) == (
        "AI Governance Principal", "Blackbaud")
    assert split_title("Especialista en Gobierno", "https://careers.acme.com/1") == ("Especialista en Gobierno", "Acme")


def test_exa_to_job_keeps_only_recent_postings():
    from jobagent.sources.exa import to_job
    text = "Requisitos: experiencia liderando equipos de datos e inteligencia artificial. " * 10
    day = date(2026, 11, 6)
    ok = {"url": "https://acme.com/jobs/1", "title": "Head of AI at Acme", "text": text,
          "publishedDate": "2026-11-01T00:00:00Z"}
    assert to_job(ok, day, 45, "q").company == "Acme"
    assert to_job({**ok, "publishedDate": None}, day, 45, "q").date_posted is None
    assert to_job({**ok, "publishedDate": "2026-08-01T00:00:00Z"}, day, 45, "q") is None
    assert to_job({**ok, "url": "https://linkedin.com/posts/x"}, day, 45, "q") is None
    assert to_job({**ok, "text": "Corto"}, day, 45, "q") is None
    assert to_job({**ok, "text": "Noticia sobre el mercado. " * 30}, day, 45, "q") is None


def test_exa_reads_hiring_linkedin_posts():
    from jobagent.sources.exa import li_post_title, to_job
    day = date(2026, 11, 14)
    head = ("# 📢 ¡Nueva oportunidad laboral | Subgerente/a de Transformación e Inteligencia Artificial! | "
            "Ana R. · LinkedIn · 2026-11-10\n\n")
    post = {"url": "https://es.linkedin.com/posts/ana_x-activity-1", "publishedDate": "2026-11-10T00:00:00Z",
            "title": "📢 ¡Nueva oportunidad laboral | Subgerente/a de Transformación e Inteligencia Artificial!",
            "text": head + "Desde Acme Search nos encontramos en búsqueda de un/a Subgerente. " * 8}
    j = to_job(post, day, 30, "q")
    assert (j.title, j.company) == ("Subgerente/a de Transformación e Inteligencia Artificial",
                                    "Ana R. (post LinkedIn)")
    musing = "# Lo que aprendí liderando equipos | Ana R. · LinkedIn\n\n" + "Reflexiones sobre cultura. " * 15
    assert to_job({**post, "title": "Lo que aprendí", "text": musing}, day, 30, "q") is None
    assert li_post_title("🚀 ¡Estamos en búsqueda de un/a Subgerente de IA! | Luis P.", "") == \
        ("Subgerente de IA", "Luis P. (post LinkedIn)")
    assert li_post_title("[Perú] En Acme Search nos encontramos en búsqueda de un(a) Gerente de Tecnología para "
                         "liderar la estrategia. | Luis P.", "")[0] == "Gerente de Tecnología"


def test_exa_waits_for_its_interval(monkeypatch):
    from datetime import timedelta

    from jobagent import graph

    calls = []
    monkeypatch.setenv("EXA_API_KEY", "k")
    monkeypatch.setattr(graph.exa, "search", lambda cfg, key, keep: calls.append(1) or [])
    state = {"config": {"exa_search": {"every_days": 7, "queries": ["q"]}, "prefilter": _rescue_cfg()}, "options": {}}
    ctx = _ctx([])
    ctx.exa_last = (date.today() - timedelta(days=3)).isoformat()
    assert graph.source_exa({**state, "ctx": ctx}) == {"raw": []} and not calls
    ctx.exa_last = (date.today() - timedelta(days=7)).isoformat()
    assert graph.source_exa({**state, "ctx": ctx})["stats"] == {"exa_ran": True} and calls


def test_exa_apply_links():
    from jobagent.sources.exa import apply_links
    page = ('<a href="https://jobs.lever.co/acme/123-abc">Apply</a> <a href="https://jobs.lever.co/acme/123-abc">x</a>'
            '<a href="https://acme.factorial.mx/apply/head-of-ai-1">y</a> <a href="https://acme.inhire.app/vagas/1">z</a>')
    assert apply_links(page, "https://acme.com/careers/head") == [
        "https://jobs.lever.co/acme/123-abc", "https://acme.factorial.mx/apply/head-of-ai-1"]
    assert apply_links(page, "https://jobs.lever.co/acme/123-abc") == ["https://acme.factorial.mx/apply/head-of-ai-1"]


def test_exa_is_closed_follows_apply_link(monkeypatch):
    from jobagent import linkedin
    from jobagent.sources import exa

    class R:
        def __init__(self, code, text="", url="https://acme.com/careers/head"):
            self.status_code, self.text, self.url = code, text, url
    monkeypatch.setattr(linkedin, "_get", lambda u: R(200, '<a href="https://jobs.lever.co/acme/1">Apply</a>'))
    monkeypatch.setattr(linkedin, "is_closed", lambda u: True)
    assert exa.is_closed("https://acme.com/careers/head") is True
    monkeypatch.setattr(linkedin, "is_closed", lambda u: False)
    assert exa.is_closed("https://acme.com/careers/head") is False
    monkeypatch.setattr(linkedin, "_get", lambda u: R(404))
    assert exa.is_closed("https://acme.com/careers/head") is True
    monkeypatch.setattr(linkedin, "_get", lambda u: None)
    assert exa.is_closed("https://acme.com/careers/head") is None


class _R:
    def __init__(self, d=None, content=b"", text=""):
        self.d, self.content, self.text = d, content, text
    def raise_for_status(self): pass
    def json(self): return self.d


def test_workday_country_facet_and_details_only_for_kept_titles(monkeypatch):
    from jobagent.sources import boards

    base = "https://acme.wd3.myworkdayjobs.com/wday/cxs/acme/Ext"
    facets = [{"facetParameter": "locationMainGroup", "values": [
        {"facetParameter": "locationCountry", "values": [{"id": "pe1", "descriptor": "Peru"},
                                                         {"id": "us1", "descriptor": "United States"}]}]}]
    posts, fetched = [], []

    def post(url, json, **kw):
        posts.append(json)
        if json["limit"] == 1:
            return _R({"facets": facets, "jobPostings": []})
        return _R({"jobPostings": [{"title": "Head of AI", "externalPath": "/job/Lima/Head_1", "locationsText": "Lima"},
                                   {"title": "Cajero", "externalPath": "/job/Lima/Cajero_2", "locationsText": "Lima"}]})

    def get(url, **kw):
        fetched.append(url)
        return _R({"jobPostingInfo": {"location": "Lima", "additionalLocations": ["Remote"],
                                      "country": {"descriptor": "Peru"}, "jobDescription": "<p>Lead AI</p>",
                                      "startDate": "2026-11-05", "externalUrl": "https://x/Head_1",
                                      "remoteType": "Hybrid"}})

    monkeypatch.setattr(boards.httpx, "post", post)
    monkeypatch.setattr(boards.httpx, "get", get)
    [j] = boards.workday("acme.wd3/Ext", "Acme", country="peru", keep=lambda j: "Head" in j.title, sleep=0)
    assert posts[1]["appliedFacets"] == {"locationCountry": ["pe1"]}
    assert fetched == [base + "/job/Lima/Head_1"]
    assert (j.location, j.description, str(j.date_posted), j.url) == (
        "Lima, Remote, Peru", "Lead AI", "2026-11-05", "https://x/Head_1")

    monkeypatch.setattr(boards.httpx, "post", lambda url, json, **kw: _R({"facets": [], "jobPostings": []}))
    assert boards.workday("acme.wd3/Ext", "Acme", country="peru") == []


def test_successfactors_ands_the_place_and_splits_it_from_the_title(monkeypatch):
    from jobagent.sources import boards

    seen = []
    rss = (b"<rss><channel><item><title>Gerente de Datos (Lima, LIM, PE)</title>"
           b"<link>https://jobs.acme.com/job/1/?feedId=null</link><description>&lt;p&gt;IA&lt;/p&gt;</description>"
           b"<pubDate>Mon, 09 Nov 2026 0:00:00 GMT</pubDate></item></channel></rss>")
    monkeypatch.setattr(boards.httpx, "get", lambda url, params, **kw: seen.append(params["keywords"]) or _R(content=rss))
    [j] = boards.successfactors("jobs.acme.com", "Acme", search=["Gerente", "Datos"], place="LIM")
    assert seen == ["(Gerente) AND (LIM)", "(Datos) AND (LIM)"]
    assert (j.title, j.location, j.url, j.description, str(j.date_posted)) == (
        "Gerente de Datos", "Lima, LIM, PE", "https://jobs.acme.com/job/1/", "IA", "2026-11-09")


def test_successfactors_skips_the_no_openings_item(monkeypatch):
    from jobagent.sources import boards

    rss = (b"<rss><channel><item><title>No hay ofertas de trabajo disponibles actualmente</title>"
           b"<link>https://x.com/a</link></item><item><title>Jefe de TI (Lima, Peru)</title>"
           b"<link>https://x.com/b</link></item></channel></rss>")
    monkeypatch.setattr(boards.httpx, "get", lambda url, params, **kw: _R(content=rss))
    assert [j.title for j in boards.successfactors("x.com", "X")] == ["Jefe de TI"]


def test_smartrecruiters_and_hiringroom_parse(monkeypatch):
    from jobagent.sources import boards

    def sr(url, **kw):
        if url.endswith("/postings"):
            return _R({"content": [{"id": "1", "name": "Gerente de TI", "releasedDate": "2026-12-01T10:00:00Z",
                                    "location": {"city": "Lima", "country": "pe"}},
                                   {"id": "2", "name": "Operador", "location": {"city": "Moquegua"}}]})
        return _R({"jobAd": {"sections": {"jobDescription": {"text": "<p>Datos</p>"}}}})
    monkeypatch.setattr(boards.httpx, "get", sr)
    [j] = boards.smartrecruiters("Acme", "Acme", keep=lambda j: "Gerente" in j.title)
    assert (j.url, j.location, j.description, str(j.date_posted)) == (
        "https://jobs.smartrecruiters.com/Acme/1", "Lima, pe", "Datos", "2026-12-01")

    card = ('<a href="/jobs/get_vacancy/{0}" class="x"><div><h4 class="name__vacancy"> {1} </h4>'
            '<span class="font-weight-light"> <i class="hr-Location-pin hrc-black"></i> San Isidro, Lima, Peru </span>'
            '</div></a>')
    listing = card.format("a1", "JEFE DE SISTEMAS") + card.format("b2", "PRACTICANTE") + card.format("a1", "JEFE DE SISTEMAS")
    got = []
    monkeypatch.setattr(boards.httpx, "get", lambda url, **kw: got.append(url) or _R(
        text=listing if url.endswith("/jobs") else '<div class="job-description-content"> SAP &amp; datos </div>'))
    [h] = boards.hiringroom("acme", "Acme", keep=lambda j: "JEFE" in j.title, sleep=0)
    assert got == ["https://acme.hiringroom.com/jobs", "https://acme.hiringroom.com/jobs/get_vacancy/a1"]
    assert (h.title, h.location, h.description) == ("JEFE DE SISTEMAS", "San Isidro, Lima, Peru", "SAP & datos")


def test_amazon_and_michaelpage_parse(monkeypatch):
    from jobagent.sources import boards

    monkeypatch.setattr(boards.httpx, "get", lambda url, **kw: _R({"jobs": [{
        "title": "Technical Account Manager", "company_name": "AWS", "normalized_location": "Lima, PE",
        "job_path": "/en/jobs/1/tam", "posted_date": "September 21, 2026", "description": "<p>Lead</p>",
        "basic_qualifications": "x", "preferred_qualifications": None}]}))
    [a] = boards.amazon("PER", "Amazon")
    assert (a.company, a.url, str(a.date_posted)) == ("AWS", "https://www.amazon.jobs/en/jobs/1/tam", "2026-09-21")

    listing = '<a href="/job-detail/gerente-de-tecnolog%C3%ADa/ref/1">a</a><a href="/job-detail/cajero/ref/2">b</a>'
    detail = ('<script type="application/ld+json">{"@type": "JobPosting", "title": "Gerente de Tecnología",'
              '"datePosted": "2026-11-04", "employmentType": "FULL_TIME", "description": "<p>Roadmap</p>",'
              '"jobLocation": {"address": {"addressLocality": "Lima", "addressCountry": "Perú"}}}</script>')
    got = []
    monkeypatch.setattr(boards.httpx, "get", lambda url, **kw: got.append(url) or _R(text=listing if "/jobs/" in url else detail))
    [m] = boards.michaelpage("www.mp.pe/jobs/tecnologia", "Michael Page", keep=lambda j: "tecnolog" in j.title, sleep=0)
    assert got[1:] == ["https://www.mp.pe/job-detail/gerente-de-tecnolog%C3%ADa/ref/1"]
    assert (m.title, m.location, m.job_type, m.description) == ("Gerente de Tecnología", "Lima, Perú", "fulltime", "Roadmap")


def test_exa_domain_queries_and_computrabajo_titles():
    from jobagent.sources.exa import query_body, to_job

    cfg = {"exclude_domains": ["junk.com"], "num_results": 5}
    q, body = query_body("Head of AI", cfg)
    assert q == "Head of AI" and body["excludeDomains"] == ["junk.com"] and "includeDomains" not in body
    q, body = query_body({"q": "Gerente TI", "domains": ["pe.computrabajo.com"]}, cfg)
    assert body["includeDomains"] == ["pe.computrabajo.com"] and "excludeDomains" not in body

    text = "Funciones: liderar la estrategia de TI. Requerimientos: 8 años. " * 10
    day = date(2026, 11, 9)
    r = {"url": "https://pe.computrabajo.com/ofertas-de-trabajo/oferta-de-trabajo-de-gerente-de-ti-en-miraflores-ABC",
         "title": "Empleo deGerente de Tecnología en Lima en Grupo Expro - Miraflores", "text": text}
    j = to_job(r, day, 30, "q")
    assert (j.title, j.company, j.location) == ("Gerente de Tecnología en Lima", "Grupo Expro", "Miraflores, Perú")
    assert to_job({**r, "url": "https://pe.computrabajo.com/trabajo-de-gerente-de-tecnologia-en-lima"}, day, 30, "q") is None


def test_exa_split_title_drops_every_board_segment():
    from jobagent.sources.exa import split_title
    assert split_title("Senior AI Solutions & Enterprise Architect en 10Pearls · Empleos remotos en LATAM · heyeco",
                       "https://heyeco.app/jobs/1") == ("Senior AI Solutions & Enterprise Architect", "10Pearls")
    assert split_title("AI Governance Lead – Remote Job at Keyrus Colombia | Find My Remote | Jobs",
                       "https://findmyremote.ai/x") == ("AI Governance Lead", "Keyrus Colombia")


def test_company_aliases_meet_the_history(tmp_path):
    ctx = _ctx([{"company": "WTW", "role": "Director de Data Strategy e Inteligencia Artificial LATAM",
                 "note": "DESCARTADA 2026-11-07"},
                {"company": "phData", "role": "Applied AI Solutions Architect", "note": "DESCARTADA"}])
    ctx.aliases = {"WTW": ["Willis Towers Watson"], "phData": ["Ph Data"]}
    copy = Job(source="exa", company="윌리스타워스왓슨(Willis Towers Watson)", url="u",
               title="Director de Data Strategy e Inteligencia Artificial LATAM")
    assert ctx.applied_match(copy)[0].startswith("WTW")
    assert ctx.applied_match(Job(source="exa", company="Ph Data in LATAM", url="u",
                                 title="Applied AI solutions Architect"))[0].startswith("phData")
    assert ctx.canon("Acme Data") == "acme data"


def test_applied_role_with_parenthesis_matches_either_title():
    """Keyrus #119: recorded as "Líder sênior de governança de IA (AI Governance Lead)", the copy came titled
    with the Portuguese part only (token sort 77 against the whole role)."""
    ctx = _ctx([{"company": "Keyrus Colombia", "role": "Líder sênior de governança de IA (AI Governance Lead)",
                 "note": "DESCARTADA 2026-11-11"}])
    ctx.aliases = {"Keyrus Colombia": ["Keyrus"]}
    for title in ("Líder sênior de governança de IA", "AI Governance Lead"):
        assert ctx.applied_match(Job(source="exa", company="Keyrus", url="u", title=title))[0]


def test_agency_reference_matches_whatever_the_company_spelling():
    """#120 duplicated #110: same Michael Page reference, company written "Michaelpage"."""
    ctx = _ctx([{"company": "Michael Page (cliente confidencial, grupo nacional)",
                 "role": "Gerente de Data & Analytics (JN-082026-7089433)", "note": "POSTULADO 2026-11-11"}])
    j = Job(source="exa", company="Michaelpage", title="GERENTE DE DATA & ANALYTICS - JN-082026-7089433",
            url="https://www.michaelpage.pe/job-detail/gerente-de-data-analytics/ref/jn-082026-7089433")
    assert ctx.applied_match(j)[0]
    other = Job(source="exa", company="Michaelpage", title="Gerente de Tecnología - JN-102026-7135929", url="u")
    assert not ctx.applied_match(other)[0]


def test_eligibility_drops_country_remote_labels():
    """Keyrus #119: an aggregator copy in Portuguese, no location, only the label "Colômbia Remoto"."""
    pf = Prefilter({"title_include": ["lead"], "title_exclude": ["junior"], "geo_keep": ["peru"], "geo_drop": ["."],
                    "eligibility_drop": [
        r"\b(col[oô]mbia|m[eé]xico|chile)\s*[-|·,]?\s*(remot[oa]|remote)\b(?![^.\n]{0,40}per[uú])"]})
    def mk(desc):
        return Job(source="exa", company="Keyrus", title="AI Governance Lead", url="u", location="", description=desc)
    assert not pf.eligible_ok(mk("há 4 semanas\n\nColômbia Remoto Tempo integral Sênior"))
    assert not pf.eligible_ok(mk("Colombia - Remote, full time"))
    assert pf.eligible_ok(mk("Colombia Remote or Peru Remote"))


def test_exa_apply_links_follow_teamtailor_from_a_copy():
    from jobagent.sources.exa import apply_links
    page = '<a href="https://knowmadmood.teamtailor.com/jobs/8437310-ai-architect-latam\\">Apply</a>'
    assert apply_links(page, "https://applypick.com/x") == ["https://knowmadmood.teamtailor.com/jobs/8437310-ai-architect-latam"]


def test_board_from_url():
    from jobagent.sources.boards import board_from_url
    assert board_from_url("https://jobs.lever.co/acme-co/123-abc") == {"provider": "lever", "slug": "acme-co"}
    assert board_from_url("https://job-boards.greenhouse.io/acme/jobs/1") == {"provider": "greenhouse", "slug": "acme"}
    assert board_from_url("https://jobs.ashbyhq.com/acme/abc") == {"provider": "ashby", "slug": "acme"}
    assert board_from_url("https://acme.wd3.myworkdayjobs.com/en-US/Ext/job/Lima/X_1") == {
        "provider": "workday", "slug": "acme.wd3/Ext"}
    assert board_from_url("https://job-boards.eu.greenhouse.io/finnapp/jobs/1") is None
    assert board_from_url("https://www.linkedin.com/jobs/view/1") is None and board_from_url(None) is None


def test_discovered_boards_from_good_postings_only(tmp_path):
    from jobagent import graph
    from jobagent.state import Context

    ctx = Context(data_dir=tmp_path, criteria="", cv={}, applied=[])
    cfg = {"boards": [{"provider": "lever", "slug": "known", "company": "Known"}], "tracker": {"watch_min": 60}}
    mk = lambda url, score, apply=None: ScoredJob(job=Job(source="exa", company="Acme", title="Head of AI", url=url,
                                                          apply_url=apply), score=score)
    scored = [mk("https://jobs.lever.co/acme/1", 80), mk("https://jobs.lever.co/known/2", 90),
              mk("https://jobs.lever.co/low/3", 40), mk("https://www.linkedin.com/jobs/view/9", 70,
                                                         "https://acme2.wd5.myworkdayjobs.com/Careers/job/x")]
    found = graph.discovered_boards(scored, cfg, ctx)
    assert [(b["provider"], b["slug"]) for b in found] == [("lever", "acme"), ("workday", "acme2.wd5/Careers")]
    assert found[1]["country"] == "peru"
    assert len(ctx.add_boards(found, "2026-11-09")) == 2 and ctx.add_boards(found, "2026-11-10") == []
    assert [b["slug"] for b in graph.all_boards(cfg, ctx)] == ["known", "acme", "acme2.wd5/Careers"]


def test_jobicy_parses(monkeypatch):
    from jobagent.sources import remote

    class R:
        def raise_for_status(self): pass
        def json(self): return {"jobs": [{"jobTitle": "Head of AI &amp; Data", "companyName": "Acme", "jobGeo": "LATAM",
                                          "url": "https://jobicy.com/jobs/1", "jobDescription": "<p>Lead</p>",
                                          "pubDate": "2026-11-08 10:00:00"}]}
    monkeypatch.setattr(remote.httpx, "get", lambda *a, **k: R())
    [j] = remote.jobicy()
    assert (j.title, j.location, j.description, str(j.date_posted)) == ("Head of AI & Data", "LATAM", "Lead", "2026-11-08")


def test_michaelpage_blocked_detail_goes_to_triage(monkeypatch):
    import httpx

    from jobagent import graph
    from jobagent.sources import boards

    listing = '<a href="/job-detail/gerente-de-ti/ref/1?ng-src=x&amp;ng-jn=y">a</a>'

    def get(url, **kw):
        if "/jobs/" in url:
            return _R(text=listing)
        resp = httpx.Response(403, request=httpx.Request("GET", url))
        raise httpx.HTTPStatusError("403", request=resp.request, response=resp)
    monkeypatch.setattr(boards.httpx, "get", get)
    [j] = boards.michaelpage("www.mp.pe/jobs/tecnologia", "Michael Page", sleep=0)
    assert (j.title, j.url) == ("Gerente de ti", "https://www.mp.pe/job-detail/gerente-de-ti/ref/1")
    assert graph.title_only(j)


def test_teamtailor_residency_knockout(monkeypatch):
    from jobagent import linkedin
    from jobagent.sources import exa

    class R:
        status_code = 200
        def __init__(self, text): self.text = text
    form = '<span class="block">¿Resides en Chile?<sup data-asterisk="true">'
    monkeypatch.setattr(linkedin, "_get", lambda u: R(form))
    assert exa.residency_required("https://tenpo.teamtailor.com/jobs/8633038-jefe-ia") == "Chile"
    monkeypatch.setattr(linkedin, "_get", lambda u: R("¿Resides en Perú?"))
    assert exa.residency_required("https://acme.teamtailor.com/jobs/1-x") is None
    assert exa.residency_required("https://jobs.lever.co/acme/1") is None


def test_dead_page_soft_404():
    from jobagent.linkedin import dead_page
    jazz = "<html><head><title>JazzHR - Inactive Career Page</title><script>x</script></head><body>This account is no longer active.</body></html>"
    assert dead_page(jazz)
    assert dead_page("<title>Careers</title><body><h1>Esta oferta ya no está disponible</h1></body>")
    live = "<title>Head of AI - Acme</title><body><h1>Head of AI</h1>" + "Requirements " * 100 + \
           "Note: once the position has been filled we close the page.</body>"
    assert not dead_page(live)
    assert not dead_page("")
    remotehunt = ('<title>AI Solution Architect at CI&amp;T</title><body><h1>AI Solution Architect</h1>'
                  '<div><strong>This job is closed.</strong> CI&amp;T took it off their careers site.</div></body>')
    assert dead_page(remotehunt)
    assert not dead_page("<body><h1>Architect</h1><p>Applications close when the role is filled.</p></body>")


def test_exa_is_closed_on_soft_404(monkeypatch):
    from jobagent import linkedin
    from jobagent.sources import exa

    class R:
        status_code, url = 200, "https://acme.applytojob.com/apply/x/Head"
        text = "<title>JazzHR - Inactive Career Page</title>"
    monkeypatch.setattr(linkedin, "_get", lambda u: R())
    assert exa.is_closed(R.url) is True
    assert linkedin.is_closed(R.url) is True


def test_exa_text_posted_dates():
    from datetime import date
    from jobagent.sources.exa import text_posted
    today = date(2026, 11, 11)
    assert text_posted("Salario no especificado\nPublicado 14 sept\n", today) == date(2026, 9, 14)
    assert text_posted("Posted on Dec 20", today) == date(2025, 12, 20)          # year-less future = last year
    assert text_posted("Fecha de publicación: 2026-10-01", today) == date(2026, 10, 1)
    assert text_posted("Publicada el 3 de noviembre de 2026", today) == date(2026, 11, 3)
    assert text_posted("Posted 3 weeks ago", today) == date(2026, 10, 21)
    assert text_posted("Publicado hace 2 días", today) == date(2026, 11, 9)
    assert text_posted("Requisitos: 5 años de experiencia", today) is None


def test_exa_to_job_drops_old_copy_with_fresh_crawl_date():
    from datetime import date
    from jobagent.sources.exa import to_job
    text = "Arquitecto de IA | TOKA\nphData América Latina (Remoto)\nPublicado 14 sept\n" + "Requisitos y responsabilidades. " * 20
    r = {"url": "https://toka.lat/ar/x/arquitecto-123", "title": "Arquitecto de IA | TOKA",
         "publishedDate": "2026-11-10T00:00:00Z", "text": text}
    assert to_job(r, date(2026, 11, 11), 30, "q") is None
    assert to_job(r, date(2026, 10, 1), 30, "q").date_posted == date(2026, 9, 14)


def test_employer_in_names_history_company(tmp_path):
    from jobagent.state import Context
    ctx = Context(data_dir=tmp_path, criteria="", cv={}, aliases={"phData": ["Ph Data"]},
                  applied=[{"company": "phData", "role": "Applied AI Solutions Architect"},
                           {"company": "AWS", "role": "TAM"}])
    assert ctx.employer_in("Arquitecto | TOKA\nphData América Latina (Remoto)") == "phData"
    assert ctx.employer_in("Partners: AWS, Snowflake") is None      # short names are skipped
    assert ctx.employer_in("Acme Corp busca arquitecto") is None


def test_redirected_away_to_listing():
    import httpx
    from jobagent.linkedin import redirected_away
    first = httpx.Response(301, request=httpx.Request("GET", "https://pe.computrabajo.com/ofertas-de-trabajo/oferta-de-trabajo-de-x-ABC"))
    gone = httpx.Response(200, request=httpx.Request("GET", "https://pe.computrabajo.com/trabajo-de-arquitecto-en-lima#ABC"),
                          history=[first])
    assert redirected_away(gone, "https://pe.computrabajo.com/ofertas-de-trabajo/oferta-de-trabajo-de-x-ABC")
    moved = httpx.Response(200, request=httpx.Request("GET", "https://acme.com/careers/head-of-ai-2"), history=[first])
    assert not redirected_away(moved, "https://acme.com/careers/head-of-ai")      # moved posting, not a listing
    direct = httpx.Response(200, request=httpx.Request("GET", "https://acme.com/jobs"))
    assert not redirected_away(direct, "https://acme.com/jobs")                   # no redirect at all


def test_exa_drops_free_host_clones():
    from datetime import date
    from jobagent.sources.exa import to_job
    text = "Head of Responsible AI\nRequirements and responsibilities. " * 20
    r = {"url": "https://jobseek.5f.unaux.com/job/2800682", "title": "Head of Responsible AI", "text": text}
    assert to_job(r, date(2026, 11, 11), 30, "q") is None
    r["url"] = "https://careers.acme.com/job/2800682"
    assert to_job(r, date(2026, 11, 11), 30, "q") is not None


def test_exa_apply_links_skip_teamtailor_non_job_pages():
    from jobagent.sources.exa import apply_links
    page = ('<a href="https://acme.teamtailor.com/jobs/123-head">x</a>'
            '<a href="https://app.teamtailor.com/companies/x/dashboard">d</a>'
            '<a href="https://acme.teamtailor.com/pages/cultura">p</a>'
            '<a href="https://acme.applytojob.com/apply/AbC/Head">j</a>')
    assert apply_links(page, "https://acme.com/c") == ["https://acme.teamtailor.com/jobs/123-head",
                                                        "https://acme.applytojob.com/apply/AbC/Head"]


def test_select_relocation_unclear_needs_min_score():
    """A role abroad that says nothing about a visa is not rescued by the watch list."""
    from jobagent.tracker import select

    cfg = {"min_score": 75, "watch_min": 60, "watch_companies": ["Acme"]}
    mk = lambda score, reloc, url: ScoredJob(job=Job(source="x", company="Acme", title="t", url=url), score=score,
                                            llm={"relocation": reloc})
    unclear, offered, high = mk(72, "unclear", "a"), mk(65, "offered", "b"), mk(80, "unclear", "c")
    assert select([unclear, offered, high], cfg) == [(high, False), (offered, True)]


def test_thin_web_search_page_goes_to_triage():
    from jobagent.graph import title_only

    stub = Job(source="exa", company="Board", title="Senior Director", url="https://board.example/job/1",
               description="Salary £105,000. Sponsor licence: Skilled Worker route. " * 5)
    post = stub.model_copy(update={"url": "https://es.linkedin.com/posts/x_activity-1"})
    full = stub.model_copy(update={"description": "Responsibilities and requirements. " * 60})
    assert title_only(stub) and not title_only(post) and not title_only(full)


def test_posting_dated_before_a_failed_application_is_that_application():
    note = "RECHAZADA 2026-11-03 sin entrevista; POSTULADO 2026-10-26 vía pipeline"
    ctx = _ctx([{"company": "Acme Talent", "role": "Subgerente de IA - EDP (Servicios financieros)", "note": note}])
    old = Job(source="exa", company="Acme Talent", title="Subgerente de Inteligencia Artificial", url="u",
              date_posted=date(2026, 10, 22))
    assert ctx.applied_match(old)[0]
    soon = old.model_copy(update={"date_posted": date(2026, 11, 10)})    # 15 days later: the same opening
    assert ctx.applied_match(soon)[0]
    new = old.model_copy(update={"date_posted": date(2026, 12, 20)})     # past RELAUNCH_DAYS: a relaunch
    same, others = ctx.applied_match(new)
    assert same is None and others[0].startswith("posible relanzamiento")


def test_copy_of_matches_hidden_employer_by_distinctive_title():
    ctx = _ctx([{"company": "Acme Global", "role": "Acme Global - Artificial Intelligence Manager (AI Manager) - "
                                                   "(LATAM CANDIDATES ONLY)", "note": "POSTULADO 2026-11-07"}])
    assert ctx.copy_of("Artificial Intelligence Manager (AI Manager) - (LATAM CANDIDATES ONLY)")
    assert ctx.copy_of("AI Manager") is None


def test_mark_applied_uses_agency_named_in_linkedin_post(tmp_path):
    from jobagent import graph
    from jobagent.state import Context

    ctx = Context(data_dir=tmp_path, criteria="", cv={}, applied=[
        {"company": "Acme Talent", "role": "Subgerente de IA - EDP", "note": "POSTULADO 2026-10-26"}])
    j = Job(source="exa", company="Daniela O. (post LinkedIn)", title="Subgerente de Inteligencia Artificial",
            url="https://es.linkedin.com/posts/x_activity-1",
            description="# Buscamos | Daniela O. · LinkedIn\n\n**Daniela O.**: Talent Acquisition @ Acme Talent")
    out = graph.mark_applied({"ctx": ctx, "config": {}, "jobs": [j]})
    assert out["candidates"][0].applied_match and out["candidates"][0].job.company == "Acme Talent"


def test_llm_provider_switch(monkeypatch):
    import pytest
    from jobagent import llm
    monkeypatch.setenv("MAAS_BASE_URL", "https://maas.test/v1")
    monkeypatch.setenv("MAAS_API_KEY", "m")
    monkeypatch.setenv("MAAS_MODEL", "glm-x")
    monkeypatch.setenv("OPENROUTER_API_KEY", "o")
    monkeypatch.delenv("OPENROUTER_MODEL", raising=False)
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    assert llm.model() == "glm-x" and str(llm.client().base_url).startswith("https://maas.test")
    monkeypatch.setenv("LLM_PROVIDER", "OpenRouter")
    assert llm.model() == llm.OPENROUTER_MODEL and "openrouter.ai" in str(llm.client().base_url)
    monkeypatch.setenv("OPENROUTER_MODEL", "")
    assert llm.model() == llm.OPENROUTER_MODEL
    monkeypatch.setenv("LLM_PROVIDER", "nope")
    with pytest.raises(ValueError):
        llm.provider()


# --- We Work Remotely "Anywhere in the World" checked at the company's ATS (2026-11-22) ---

WWR_FIXTURES = __import__("pathlib").Path(__file__).parent / "fixtures" / "wwr"


def _wwr_http(monkeypatch, calls=None):
    """RSS and Greenhouse boards from fixtures; any other board answers 404."""
    import re

    import httpx

    def get(url, **kw):
        if calls is not None:
            calls.append(url)
        req = httpx.Request("GET", url)
        if "weworkremotely.com" in url:
            return httpx.Response(200, content=(WWR_FIXTURES / "remote-jobs.rss").read_bytes(), request=req)
        m = re.match(r"https://boards-api\.greenhouse\.io/v1/boards/([\w-]+)/jobs$", url)
        f = m and WWR_FIXTURES / f"greenhouse_{m[1]}.json"
        if f and f.exists():
            return httpx.Response(200, content=f.read_bytes(), request=req)
        return httpx.Response(404, request=req)

    monkeypatch.setattr(httpx, "get", get)


def test_wwr_anywhere_takes_the_location_from_the_company_ats(monkeypatch):
    from jobagent.sources import remote

    _wwr_http(monkeypatch)
    got = {j.company: j for j in remote.weworkremotely() if j.title != "Chief of Staff"}
    ld, gl, sb = got["LaunchDarkly"], got["Grafana Labs"], got["Storyblok"]
    # region-locked at the source: the real location reaches the prefilter and the LLM, and counts as checked
    assert ld.location == "Remote - US" and not ld.region_unverified
    assert ld.apply_url == "https://job-boards.greenhouse.io/launchdarkly/jobs/8109676003"
    assert gl.location.startswith("USA") and not gl.region_unverified      # found as grafanalabs, by title
    # Storyblok: found by the gh_jid link on its own domain, but Greenhouse only says "Remote" (its careers page
    # says Europe): not confirmed open, so it stays unverified
    assert sb.location == "Remote" and sb.region_unverified
    assert sb.apply_url == "https://www.storyblok.com/job?gh_jid=5028595101"


def test_wwr_anywhere_without_a_company_posting_is_unverified(monkeypatch):
    from jobagent.sources import remote

    _wwr_http(monkeypatch)
    got = {j.title: j for j in remote.weworkremotely()}
    assert got["Head of AI"].location == "Anywhere in the World" and got["Head of AI"].region_unverified
    usa = got["Chief of Staff"]       # region given by WWR itself: no lookup, the prefilter decides
    assert usa.location == "USA Only" and not usa.region_unverified and usa.apply_url is None


def test_wwr_lookups_only_for_kept_postings(monkeypatch):
    from jobagent.sources import remote

    calls = []
    _wwr_http(monkeypatch, calls)
    got = remote.weworkremotely(keep=lambda j: j.company == "Grafana Labs")
    assert [u for u in calls if "weworkremotely" not in u] == [
        "https://boards-api.greenhouse.io/v1/boards/grafanalabs/jobs"]
    assert not next(j for j in got if j.company == "Grafana Labs").region_unverified
    assert next(j for j in got if j.title.startswith("Director, Internal")).location == "Anywhere in the World"


def test_origin_slugs_and_region():
    from jobagent.sources import origin

    assert origin.slugs("Grafana Labs") == ["grafanalabs", "grafana-labs", "grafana"]
    assert origin.slugs("Acme, Inc.") == ["acme"]
    assert not origin.confirms_region("Remote") and not origin.confirms_region(" 100% Remote ")
    assert origin.confirms_region("Remote - US") and origin.confirms_region("Anywhere")
    assert origin.confirms_region("Remote · LATAM")


def test_origin_does_not_guess_between_regional_variants():
    from jobagent.sources.origin import _match

    posted = [Job(source="greenhouse", company="c", title=f"Account Executive - {r}", url=f"https://x/jobs/{i}")
              for i, r in enumerate(["USA", "UK"])]
    assert _match("Account Executive", posted, None) is None
    assert _match("Account Executive", posted, "1").title.endswith("UK")


def test_unverified_anywhere_is_never_open_to_peru():
    j = Job(source="weworkremotely", company="c", title="t", url="u", location="Anywhere in the World",
            region_unverified=True)
    assert scoring._apply_board_rule(_score(remote_eligibility="peru_ok"), j).remote_eligibility == "unclear"
    assert scoring._apply_board_rule(_score(remote_eligibility="latam"), j).remote_eligibility == "latam"
    checked = j.model_copy(update={"region_unverified": False})
    assert scoring._apply_board_rule(_score(remote_eligibility="peru_ok"), checked).remote_eligibility == "peru_ok"
    assert "location_note" in scoring._user(j) and "location_note" not in scoring._user(checked)


def test_origin_follows_an_ats_link_in_the_listing_html(monkeypatch):
    from jobagent.sources.origin import Resolver

    _wwr_http(monkeypatch)
    j = Job(source="weworkremotely", company="LD", title="AI Ops Director", url="u", location="Anywhere in the World")
    raw = '&lt;a href="https://job-boards.greenhouse.io/launchdarkly/jobs/8109676003"&gt;Apply&lt;/a&gt;'
    got = Resolver().check(j, raw)          # neither the name nor the title would find it: the link and id do
    assert got.location == "Remote - US" and not got.region_unverified
    assert Resolver().check(j).region_unverified


# --- OpenRouter daily cap -> MaaS for the rest of the run; non-Spanish postings use the EN CV (2026-12-13) ---

def _llm_env(monkeypatch):
    from jobagent import llm
    monkeypatch.setattr(llm, "_fallen_back", False)
    monkeypatch.setenv("LLM_PROVIDER", "openrouter")
    monkeypatch.setenv("OPENROUTER_API_KEY", "o")
    monkeypatch.setenv("MAAS_BASE_URL", "https://maas.test/v1")
    monkeypatch.setenv("MAAS_API_KEY", "m")
    monkeypatch.setenv("MAAS_MODEL", "glm-x")
    return llm


def _status_error(code: int, msg: str):
    import httpx
    from openai import APIStatusError
    req = httpx.Request("POST", "https://openrouter.ai/api/v1/chat/completions")
    return APIStatusError(msg, response=httpx.Response(code, request=req), body=None)


def _score_json(lang="es"):
    import json
    return json.dumps({"dims": {d: 50 for d in scoring.DIMENSIONS}, "requires_operator_leadership": False,
                       "lane": "B", "lang": lang, "english_work": "unspecified", "seniority_real": "lead",
                       "gaps": [], "summary": "ok", "keywords": []})


def _fake_client(monkeypatch, fail_on: str | None, calls: list, content=None):
    """Chat client whose create() raises OpenRouter's daily cap while `fail_on` is the model in use."""
    from types import SimpleNamespace as NS
    from jobagent import llm

    def create(model, **kw):
        calls.append(model)
        if model == fail_on:
            raise _status_error(429, "Error code: 429 - Rate limit exceeded: free-models-per-day. Add 10 credits")
        return NS(choices=[NS(message=NS(content=content or _score_json()))])
    monkeypatch.setattr(scoring, "client", lambda: NS(chat=NS(completions=NS(create=create))))
    monkeypatch.setattr(scoring, "model", llm.model)


def test_openrouter_daily_cap_falls_back_to_maas(monkeypatch):
    llm = _llm_env(monkeypatch)
    calls = []
    _fake_client(monkeypatch, llm.OPENROUTER_MODEL, calls)
    job = Job(source="x", company="C", title="Head of AI", url="https://x/1")
    s = scoring.score(job, "criteria")
    assert s.lane == "B" and calls == [llm.OPENROUTER_MODEL, "glm-x"]
    assert llm.provider() == "maas" and llm.configured() == "openrouter"
    scoring.score(job, "criteria")                  # the rest of the run stays on MaaS
    assert calls[-1] == "glm-x" and calls.count(llm.OPENROUTER_MODEL) == 1


def test_no_fallback_for_other_errors_or_without_maas(monkeypatch):
    import pytest
    llm = _llm_env(monkeypatch)
    assert not llm.fall_back(_status_error(429, "Rate limit exceeded: free-models-per-min"))
    assert not llm.fall_back(_status_error(500, "per-day"))
    monkeypatch.delenv("MAAS_API_KEY")
    calls = []
    _fake_client(monkeypatch, llm.OPENROUTER_MODEL, calls)
    with pytest.raises(Exception, match="per-day"):
        scoring.score(Job(source="x", company="C", title="T", url="https://x/2"), "criteria")
    assert llm.provider() == "openrouter"


def test_lang_other_than_spanish_uses_english_cv():
    assert scoring.LLMScore.model_validate_json(_score_json("pt")).lang == "en"
    assert scoring.LLMScore.model_validate_json(_score_json("ES")).lang == "es"
    assert scoring.LLMScore.model_validate_json(_score_json("en")).lang == "en"


# --- CV by market: photo only where expected, eligibility on the contact line (2026-12-13) ---

def _tiny_png(path):
    import struct
    import zlib

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xffffffff)
    raw = b"".join(b"\x00" + b"\xff\xff\xff" * 3 for _ in range(4))
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 3, 4, 8, 2, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))
    return path


def test_market_errors_photo_rules(tmp_path):
    from jobagent import postular
    photo = _tiny_png(tmp_path / "p.png")
    assert postular.market_errors({"market": "peru"}, photo) == []
    assert postular.market_errors({"market": "latam"}, None) == []
    assert "photo on a us-remote" in postular.market_errors({"market": "us-remote"}, photo)[0]
    assert "plan.market" in postular.market_errors({}, None)[0]
    assert "not found" in postular.market_errors({"market": "peru"}, tmp_path / "none.jpg")[0]
    assert postular.photo_path({"photo": True}, tmp_path) == tmp_path / "Fotos" / "CV - foto.jpg"
    assert postular.photo_path({}, tmp_path) is None


def test_apply_plan_adds_floating_photo_and_eligibility(tmp_path):
    import docx
    from jobagent import postular
    master = tmp_path / "m.docx"
    d = docx.Document()
    for t in ("NAME", "Old headline", "Lima | +51 | me@x"):
        d.add_paragraph(t)
    d.save(master)
    out = tmp_path / "o.docx"
    postular.apply_plan(master, {"headline": "New", "eligibility": "Open to relocation"}, out,
                        _tiny_png(tmp_path / "p.png"))
    o = docx.Document(out)
    assert [p.text for p in o.paragraphs][:3] == ["NAME", "New", "Lima | +51 | me@x | Open to relocation"]
    xml = o.paragraphs[0]._p.xml
    assert "wp:anchor" in xml and "wp:inline" not in xml and "<wp:align>right</wp:align>" in xml


def test_wrapped_page_title_meets_recorded_role():
    """#327: an Exa page title wraps the role in extra text; the discarded #309 must still block it."""
    ctx = _ctx([{"company": "FullStack", "role": "Forward Deployed Engineer (Python + AI) - Remote - Latin America",
                 "note": "DESCARTADA 2026-12-11 (Issue #309)"}])
    j = Job(source="exa", company="FullStack", url="u", title="Forward Deployed Engineer (Python + AI) - Remote - Latin "
            "America - FullStack is hiring a Forward Deployed Engineer (Python + AI) - Remote - Latin America in Lima")
    assert ctx.applied_match(j)[0]
    assert ctx.applied_match(j.model_copy(update={"title": "Engineering Manager"}))[0] is None


def test_status_field_counts_as_failed():
    from jobagent.state import failed
    assert failed({"note": "POSTULADO 2026-11-01", "status": "rejected"})
    assert failed({"note": "SIN RESPUESTA"}) and not failed({"note": "POSTULADO", "status": "interview"})


def test_record_stage_rewrites_only_that_entry(tmp_path):
    import yaml
    from jobagent import postular
    f = tmp_path / "applied.yml"
    f.write_text("# history\ncompany_aliases:\n  WTW: [Willis]   # keep me\napplied:\n"
                 "- company: Acme\n  role: Head of AI\n  note: 'DESCARTADA 2026-12-01 (Issue #12): copia'\n"
                 "# a comment between entries\n"
                 "- company: Acme\n  role: Head of AI\n  note: 'POSTULADO 2026-12-02 vía pipeline (Issue #12)'\n"
                 "- company: Other\n  role: CTO\n  note: 'POSTULADO 2026-12-03 (Issue #120)'\n", encoding="utf-8")
    postular.record_stage(f, 12, "screening", "2026-12-05")
    e = postular.record_stage(f, 12, "interview", "2026-12-09", "panel técnico")
    text = f.read_text(encoding="utf-8")
    data = yaml.safe_load(text)["applied"]
    assert "# keep me" in text and "# a comment between entries" in text
    assert data[0].get("status") is None and data[2].get("status") is None      # discard and #120 untouched
    assert data[1]["status"] == "interview" == e["status"]
    assert [s["stage"] for s in data[1]["stages"]] == ["screening", "interview"]
    assert data[1]["stages"][1]["note"] == "panel técnico"
    import pytest
    f.write_text("applied:\n- company: A\n  role: R\n  note: 'DESCARTADA (Issue #7)'\n", encoding="utf-8")
    with pytest.raises(SystemExit, match="only a discarded"):
        postular.record_stage(f, 7, "rejected", "2026-12-05")


LINKEDIN_EXA_TEXT = """# AI Program Manager at Encora Inc. — Lima, Peru | LinkedIn Jobs

 Encora Inc. Lima, Peru

 10 hours ago

 Be among the first 25 applicants

Job Title: AI Program Manager. Location: Residents in Peru, Colombia, Mexico. Work Modality: Remote.
Key Responsibilities: lead and govern multiple Enterprise AI programs, define program roadmaps, governance
frameworks and integrated project plans; oversee scope, budgets, resource allocation, dependencies, risks and
quality; manage vendor relationships and contracts; report progress and risks to executive stakeholders.

- ### Seniority level

 Mid-Senior level

© 2026 Agree & Join LinkedIn"""


def test_linkedin_describe_fills_empty_postings_from_the_exa_index(monkeypatch):
    import httpx
    from jobagent.sources import jobspy_src

    empty = Job(source="linkedin", company="Encora", title="AI Program Manager",
                url="https://www.linkedin.com/jobs/view/4501985558", description="")
    missing = Job(source="linkedin", company="X", title="Gerente de TI",
                  url="https://www.linkedin.com/jobs/view/111", description="")
    full = Job(source="linkedin", company="Y", title="Arquitecto", url="https://www.linkedin.com/jobs/view/222",
               description="ya tiene texto")
    other = Job(source="indeed", company="Z", title="Head of AI", url="https://pe.indeed.com/viewjob?jk=1", description="")
    jobs = [empty, missing, full, other]
    assert jobspy_src.describe(jobs, None) is jobs

    sent = {}
    def post(url, headers, json, timeout):
        sent.update(url=url, json=json)
        return httpx.Response(200, json={"results": [{"url": empty.url, "text": LINKEDIN_EXA_TEXT},
                                                     {"url": missing.url, "text": "# Sign in | LinkedIn"}]},
                              request=httpx.Request("POST", url))
    monkeypatch.setattr(httpx, "post", post)
    got = jobspy_src.describe(jobs, "key")
    assert sent["json"]["urls"] == sorted([empty.url, missing.url])     # only empty LinkedIn job pages
    assert "Residents in Peru" in got[0].description and "Seniority level" not in got[0].description
    assert "Agree & Join" not in got[0].description
    assert got[1].description == "" and got[2] is full and got[3] is other   # a login stub stays empty

    def down(*a, **k):
        raise httpx.ConnectError("down")
    monkeypatch.setattr(httpx, "post", down)
    assert jobspy_src.describe(jobs, "key") is jobs


def test_linkedin_posting_still_without_description_goes_to_triage():
    from jobagent.graph import title_only

    view = Job(source="linkedin", company="X", title="Gerente de TI", url="https://www.linkedin.com/jobs/view/1",
               description="")
    assert title_only(view)
    assert not title_only(view.model_copy(update={"description": "texto " * 100}))


def test_graph_runs_describe_between_company_check_and_mark_applied():
    from jobagent import graph

    g = graph.build().get_graph()
    edges = {(e.source, e.target) for e in g.edges}
    assert ("company_check", "describe") in edges and ("describe", "mark_applied") in edges
