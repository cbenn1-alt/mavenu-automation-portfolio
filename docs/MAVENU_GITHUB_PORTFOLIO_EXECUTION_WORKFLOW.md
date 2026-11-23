# Mavenu Group — GitHub Portfolio Execution Workflow

**Control ID:** MAV-WORKFLOW-001  
**Effective:** 2026-11-22  
**Status:** Approved sequence for planning; individual products and customer releases remain independently gated.  
**Primary catalog:** [Master AI SaaS Portfolio Registry](MAVENU_GROUP_MASTER_AI_SAAS_PORTFOLIO_REGISTRY_2026.md) · [Native Google Sheet](https://docs.google.com/spreadsheets/d/1bUmXPNkDjfMC46aNhsRNVF-varjgkZUSUj51pbpyl7U/edit)

> **Counting rule.** The 53 slots equal 10 initial business-platform families + 23 automation projects + five first full-stack projects + five first intelligence projects + five second full-stack projects + five second intelligence projects. A slot is not evidence of a deployed SaaS product. The ten intelligence slots now **also explicitly cover applied electromagnetics and statistical signal processing**; these are integrated disciplines, **not ten additional products**. Separately planned: 38 Base44 CRM builds, 38 initial sales campaigns, and 228 potential channel-specific social assets (38 campaigns × six channels). The earlier historical 35-platform PDF has not been recovered.

## A. Ten-stage execution order

| Stage | Workstream | Stable IDs | Count | Required result / transition gate |
|---|---|---|---:|---|
| W01 | Initial ten AI SaaS platform families | M01–M10 | 10 | One reviewed charter per family; buyer, problem, data, legal boundary, priority, prototype plan, and source status |
| W02 | Automation Portfolio AI SaaS projects | AP-P01–P05, AP-N01–N03, AP-Q01–Q10, AP-S01–S05 | 23 | Reproducible checkout, evidence-backed tests, honest synthetic/production labels, project-level roadmap |
| W03 | Full Stack Mastery — first five | FS-A01–A05 | 5 | Reusable tenant, API, access, billing and deployment reference implementations with test evidence |
| W04 | Base44 CRM builds with dashboards | CRM-01–CRM-38 | 38 | 38 scoped workspace/build records mapped to the first 38 catalog IDs; correct KPIs, roles, duplicate controls and access checks |
| W05 | Initial sales campaigns | SALE-01–SALE-38 | 38 | Buyer-validation and outreach plans attached to the same first 38 records; launch requires separate eligibility review |
| W06 | First five GEOINT/SIGINT/MASINT + electromagnetics/signal processing | INT-A01–A05 | 5 | Traceable scientific tests, independent reference baselines, calibrated error budget and defensible research outputs |
| W07 | Full Stack Mastery — second five | FS-B01–B05 | 5 | Evaluation tooling, streaming/events, analytics, workflow and extensibility prototypes |
| W08 | Second five GEOINT/SIGINT/MASINT + electromagnetics/signal processing | INT-B01–B05 | 5 | Advanced radio-frequency, spectral, detection and sensor-fusion research, each with lawful input and domain review |
| W09 | Facebook and LinkedIn announcements | SOC-xx-01 and SOC-xx-02 | Up to 76 | Two source-verified announcement drafts per commercial/research-eligible campaign; no unsupervised publishing |
| W10 | Instagram, X, TikTok and Threads artifacts | SOC-xx-03…06 | Up to 152 | Four channel-adapted assets per eligible campaign; proofs, approval and publishing record |

**Critical scope rule:** W04/W05 map to *only the first 38 catalog IDs*: M01–M10 (10), AP-P01–P05 (5), AP-N01–N03 (3), AP-Q01–Q10 (10), AP-S01–S05 (5), and FS-A01–FS-A05 (5). The later ten intelligence projects and later five full-stack projects are outside this initial 38-campaign cohort. No assumption that 38 internal R&D projects justify 38 real sales launches.

## B. GitHub repository architecture and source-of-truth

- **Public process and catalog:** this repository, `cbenn1-alt/mavenu-automation-portfolio`. Preserve the master register and these workflow instructions here. It may contain only public, synthetic or licensed examples.
- **Commercial home-services build:** `cbenn1-alt/AI-Receptionist-Missed-Call-Recovery-Platform-for-Home-Service-Contractors` (private at time of workflow drafting). The first sellable product is one AI Receptionist package bundling AP-Q01…AP-Q05; do **not** inflate this into five paying-product lines.
- **Intelligence research:** `cbenn1-alt/GEOINT-Projects` (private at time of workflow drafting). Keep detailed RF/SAR/MASINT research there when publication, rights, or review boundaries warrant it; the public master register holds only safe high-level references.
- **Portfolio crosswalk:** the linked Google Sheet is the editable owner for slot identities, CRM/campaign mapping and status. Mirror material decisions into the GitHub registry as a version-controlled read-only representation.

**Suggested new folders within this repository (do not assert they exist):**

```text
docs/
  MAVENU_GROUP_MASTER_AI_SAAS_PORTFOLIO_REGISTRY_2026.md
  MAVENU_GITHUB_PORTFOLIO_EXECUTION_WORKFLOW.md
  portfolio/
    charters/M01.md ... INT-B05.md
    decisions/               # approval / no-go records
    stage-evidence/          # evidence manifests and metrics
    crm/                     # specifications / no buyer PII
    sales/                   # consent, eligibility and outreach plans
    communications/          # controlled public drafts and claim sources
```

Do **not** create 53 repositories by default. Keep a portfolio register, reuse existing project repos, and create a separate new repo only when deployment ownership, restricted visibility, licensing, build isolation, or lifecycle independently warrants it.

## C. One work-package definition for every ID

An issue or charter must contain all of the following before coding:

```yaml
project_id: "M01"                  # immutable; e.g. AP-Q01, FS-A01, INT-A01, CRM-01
linked_product_id: "M01"           # CRM/sales/artifact must reference their parent
workstream: "W01"
title: "Mavenu RevenueOS"
status: "proposed"                 # proposed | scoped | implementing | tested | pilot | commercial | blocked | retired
evidence_status: "reconstructed"  # source_verified | reconstructed | newly_proposed
owner: "TBD"
buyer_or_operator: "TBD"
measured_problem: "TBD"
data_rights: "TBD"
human_authority: "TBD"
excluded_uses: "TBD"
baseline: "TBD"
exit_test: "TBD"
source_urls: []
dependencies: []
risk_tier: "TBD"
budget_cap: "not_authorized"
release_gate: "not_reviewed"
```

**Issue title convention:** `[W04][CRM-01][M01] Base44 dashboard — discovery / MVP / validation`.  
**Branch convention:** `feat/<stable-id>-vNNN-<slug>`.  
**PR title convention:** `<stable-id> VNNN — <testable increment>`.  
**Commit messages:** imperative, scoped, evidence-based. PRs should link the charter, source issue, test results, risk disposition and rollback.

Use one product version/increment per PR where the existing repository requires that pattern. Do not assume every prototype has already passed all 120 increments.

## D. Standard project lifecycle and decision gates

**Selection / G0 (before paid building):** confirmed problem and owner; prior-art and incumbent-tool check; permitted/available data; economic or research rationale; evidence and budget feasibility. A project may be intentionally research-only.

**Mavenu Architecture V1–V120** (development *increments*, not product counts):

| Phase | Increments | Exit evidence |
|---|---|---|
| 01 Prototype foundation | V1–V10 | Reproducible thin slice and synthetic demo |
| 02 Data correctness | V11–V20 | Validated units, timestamp semantics, provenance, negative tests |
| 03 Storage data model | V21–V30 | Recovery / migration tests; **G1 technical foundation** |
| 04 Analyst workflows | V31–V40 | Auditable human task and override |
| 05 Baseline modeling | V41–V50 | Reproducible benchmark outperforming or justifying departure from simple rules |
| 06 Domain validation | V51–V60 | Subject-matter acceptance; **G2 domain-validated MVP** |
| 07 Enterprise security | V61–V70 | Threat model, roles, secrets, tenancy, tests |
| 08 Customer integration | V71–V80 | Safe, permissioned, contract-tested interfaces; **G3 integration** |
| 09 Forecasting / explainability | V81–V90 | Calibrated value or documented nonforecast alternative |
| 10 Operational pilot | V91–V100 | Measured sponsor-confirmed outcome; **G4 pilot acceptance** |
| 11 Commercial readiness | V101–V110 | Pricing, terms, billing, onboarding and support evidence |
| 12 Productization / scale | V111–V120 | Repeatable deployment and economics; **G5 scalable product** |

A GitHub pull request merge or passing automated tests alone never establishes commercial readiness or release authority.

## E. W01-W03: commercial families, automation and first five full-stack projects

**W01:** Preserve stable M01…M10 IDs and reconstruct exact names from primary records when available. Required per family: one-page charter, target ICP, purchased-workflow hypothesis, appropriate operating/legal domain boundaries, dependencies on Mavenu Core, 3 synthetic demo scenarios, cost-to-serve estimate, and a pass/revise/stop decision. Prioritize a narrow first commercial wedge rather than simultaneous launches.

**W02:** Keep all 23 individual GitHub P/N/Q/S project identities, but classify each as (a) direct product engine, (b) internal reusable infrastructure, (c) defensive lab, or (d) research demonstration. Record tests and model limitations. S/N cybersecurity, evidence-management and forensic training projects require explicit authorization/consent boundaries and should default to educational/research status rather than direct buyer outreach.

**W03:** First five provisional full-stack projects are FS-A01 multi-tenant foundation, FS-A02 API orchestration, FS-A03 identity/audit administration, FS-A04 subscriptions/onboarding, FS-A05 observability/deployment. Confirm original titles before representing these as recovered historical names. Shared implementation can serve multiple products without duplicating repositories.

## F. W04-W05: 38 Base44 CRMs and sales campaigns

Create 38 work packages with deterministic one-to-one mapping `CRM-01` / `SALE-01` → M01, continuing through `CRM-38` / `SALE-38` → FS-A05.

**Base44 CRM acceptance per ID:** ICP and account fields; lifecycle states; source/consent metadata; assigned human owner; lead deduplication; pipeline dashboard with numerator/denominator definitions; event/audit history; exports; tenant and role controls; access/retention review; synthetic-fixture demonstration. A shared Base44 dashboard template may underpin the 38 separate *build records*. **No claims of 38 independently deployed applications** without evidence.

**Sales campaign acceptance per ID:** proven sellable use case (or explicitly `market_research_only`); lawful contact provenance and channel-consent checks; value proposition restricted to tested capabilities; 10–30 verified ICPs for discovery as capacity permits; human-reviewed email / demo / follow-up; negative-response and suppression handling; separately recorded interviews, qualified interest, signed pilots, invoice, and **collected cash**. Do not run outreach automatically because a CRM was provisioned. For research-only, internal-security and national-security technical artifacts, the valid outcome may be `not_for_sale` or `partner_research`, rather than a sales campaign.

**Decision rule:** Stage W05 may prepare 38 campaign records while public/external outreach is activated only for product IDs passing legality, technical claims, buyer fit, privacy and owner approval.

## G. W06 and W08: intelligence, electromagnetics and statistical signal processing

These are **ten existing intelligence slots** with expanded disciplinary coverage, not new product counts. Their previously recorded project names remain placeholders except **INT-A01**, which has a GitHub directory and README.

| ID | Existing catalog focus | Electromagnetics / signal-processing evidence to require |
|---|---|---|
| INT-A01 | Multisensor Surface-Water Change Detection | Optical/SAR radiometry, co-registration assumptions, radar backscatter validity, fusion disagreement masks, reproducible reference confusion matrix |
| INT-A02 | SAR Maritime Object Detection & Tracking | SAR measurement model, speckle/clutter baselines, CFAR threshold calibration, Pd/Pfa, position error and false detection review |
| INT-A03 | Geospatial Terrain & RF Propagation Intelligence | Antenna geometry, polarization/frequency assumptions, path-loss baseline, terrain model accuracy, propagation-model uncertainty |
| INT-A04 | Multisource Geospatial Intelligence Fusion | Timestamp/geodetic frame conversions, sensor uncertainty, Bayesian or evidence-weighted fusion, abstention and held-out tests |
| INT-A05 | Infrastructure Change & Anomaly Intelligence | Change-point/spectral detection, seasonal confounds, repeatability, uncertainty intervals and independent labeled examples |
| INT-B01 | SIGINT Spectrum Occupancy & Interference Analytics | Calibrated spectrum/PSD estimation, receiver noise-floor model, signal detection vs false-alarm tradeoff, legitimate observation scope |
| INT-B02 | Passive RF Emitter Geolocation & Tracking | Antenna/receiver calibration, TDOA/FDOA/DOA geometry, estimator covariance, sensor synchronization, ambiguity assessment |
| INT-B03 | Radar/RF Sensor Health & Electronic Protection Analytics | Radar range/Doppler/array measurement validity, beamforming and interference diagnostics, robust estimation, controlled resilience tests |
| INT-B04 | MASINT Multispectral & Thermal Anomaly Detection | Emissivity/radiometric assumptions, sensor response, temperature retrieval error, controlled anomaly baselines |
| INT-B05 | Cross-Cued EO, SAR & RF Sensor Fusion | Synchronized multi-modal uncertainty, track-association error, calibrated likelihoods, data lineage, sensor-failure and abstention tests |

**Required research discipline:** state the forward measurement model; SI units and reference frames; instrument calibration and physics assumptions; sampling/aliasing; noise/clutter distribution; detection/estimation loss function; independent baseline; error bars; reproducibility hashes; simulation-vs-observation status; reviewer signoff. Use synthetic, public or expressly licensed datasets only. A model result is not an operationally certified sensor claim.

**Boundaries:** No unauthorized interception, live emitters, sensing deployments, restricted data, or unreviewed operational use. Keep detailed research in the private research repository when warranted; marketing should contain only approved high-level descriptions.

## H. W07: second five full-stack mastery projects

FS-B01 streaming/event integration; FS-B02 AI evaluation & assurance; FS-B03 analytics and metric semantics; FS-B04 workflow/policy builder; FS-B05 developer SDK and extensibility. All labels are provisional. These should be cross-used across eligible business and intelligence projects; measure reuse, test portability, compatibility and reliability rather than counting raw feature additions.

## I. W09-W10: channel assets and publication approval

For **each sales-eligible campaign** `SALE-xx`, W09 has `SOC-xx-01` (Facebook) and `SOC-xx-02` (LinkedIn); W10 has `SOC-xx-03` Instagram, `SOC-xx-04` X, `SOC-xx-05` TikTok, and `SOC-xx-06` Threads. This preserves the planned **228 total** as an upper-bound asset matrix, **not 228 published posts**.

Each draft must link source claims, product/version and owner-approved status; identify visual asset rights; avoid fabricated users/ROI/results; exclude confidential code/data and unsafe technical particulars; have channel-appropriate caption, CTA (when applicable), size and alt text. Election-related materials should be nonpartisan, source-grounded public information. For research-only projects, use educational updates or mark publication `not_applicable`.

**Release states:** `concept` → `draft` → `fact_checked` → `brand_legal_reviewed` → `approved` → `published` (with exact URL and timestamp). GitHub does not itself publish the posts; do not add automatic social posting without express authorization and platform-compliant integrations.

## J. Continuous GitHub development operations

1. **At intake:** issue + charter + stable ID + parent + owner + risk + documented acceptance criteria. The Google Sheet and GitHub registry must agree.
2. **At build:** branch per increment; deterministic fixtures; unit/integration/negative tests; secret scanning, static analysis and dependency checks; minimal documented API contract; avoid introducing unapproved external writes.
3. **At PR:** code review; security/privacy delta; source provenance; reproducible test command/output; benchmark vs baseline; rollback and data-migration note; decision owner.
4. **At binding gate:** explicit pass/conditional/blocked decision signed by accountable reviewer. A failed gate blocks the next applicable deployment, even if CI is green.
5. **At pilot:** signed SOW and permitted data, observed task baseline, comparator, issue and incident log, quantified outcome, customer sponsor review.
6. **At commercial release:** verified legal/commercial rights, priced offer, usable onboarding/support, billing collection and measured unit economics. External customer integration requires additional written permissions.
7. **At portfolio review:** weekly review open PRs and blockers; monthly update customer evidence, burn, duplication, archived projects and GitHub/Sheet parity. Never fabricate status from project number.

### Priority and sequencing overrides

The ordered stages are a **portfolio taxonomy and delivery queue**, not a commitment to block a viable M01 commercial pilot until 53 research projects are developed. Assign one cash-generating primary product (currently the home-services AI receptionist) a small, independently gated team; reuse its Q01–Q05 engines; conduct restricted or speculative research in separate capacity. Unless staffed and funded independently, do not initiate 38 campaigns, 38 dashboard implementations and ten sensing research builds simultaneously.

### Completion definition

This overall workflow is **instituted** when the canonical 53-slot list is current, all 38+38 crosswalk IDs exist, scope/status/source rules are documented, each active issue has acceptance criteria, and no external release bypasses review. It is **not complete as a production portfolio** until independently supported product-specific readiness decisions exist.

## K. Required next issue

Open one `[PORTFOLIO] W01–W10 execution adoption` tracking issue linked to this document and the master register. Its checklist should include validating reconstructed names, assigning owners, auditing the 23 prototype statuses, selecting one first commercialization candidate, and creating only the immediately justified charters/CRMs/launch artifacts.
