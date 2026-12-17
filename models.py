"""Pydantic models for every tool result and for the final report.

Tools return these objects; the agent loop turns them into JSON for Claude with
model_dump_json(), and the audit log stores the same JSON. Keeping one shape for
each result means the risk rules, the report and the audit trail all read the
same fields.
"""

from typing import Literal, Optional

from pydantic import BaseModel, Field

EntityType = Literal["person", "company"]
Tier = Literal["strong", "possible", "weak"]
Rating = Literal["LOW", "MEDIUM", "HIGH", "REFER", "INCOMPLETE", "NOT ACTIVE"]
ReviewStatus = Literal["pending", "cleared", "escalated"]


# ---------------------------------------------------------------- sanctions

class SanctionsMatch(BaseModel):
    matched_name: str
    entity_id: str
    list_schema: str = Field(description="OpenSanctions schema, e.g. Person, Company, Organization")
    countries: str
    sanctions: str
    list_birth_dates: list[str] = []
    lists: list[str] = Field([], description="screened lists this entity is on")
    match_type: Literal["exact", "fuzzy"]
    token_sort_score: float
    token_set_score: float
    final_score: float
    matched_tokens: list[str] = Field(description="query word = list word pairs that matched")
    tier: Tier
    tier_reason: str


class SanctionsResult(BaseModel):
    checked_name: str
    entity_type: EntityType
    birth_year: Optional[int] = None
    birth_month: Optional[int] = None
    strong_matches: list[SanctionsMatch] = []
    possible_matches: list[SanctionsMatch] = []
    weak_matches: list[SanctionsMatch] = []
    threshold: float
    lists_screened: list[str] = []
    more_matches_not_shown: int = Field(0, description="other listed entities that also matched (common names)")
    data_loaded_at: str
    data_as_of: str
    message: Optional[str] = None


# ---------------------------------------------------------------- Companies House

class CompanyCandidate(BaseModel):
    company_number: str
    name: str
    status: Optional[str] = None
    company_type: Optional[str] = None
    date_of_creation: Optional[str] = None
    address: Optional[str] = None


class SearchResult(BaseModel):
    query: str
    selected: Optional[CompanyCandidate] = None
    ambiguous: bool
    candidates: list[CompanyCandidate] = []
    note: str


class Officer(BaseModel):
    name: str
    role: str
    appointed_on: Optional[str] = None
    birth_year: Optional[int] = None
    birth_month: Optional[int] = None
    nationality: Optional[str] = None
    entity_type: EntityType


class PSC(BaseModel):
    name: Optional[str] = None
    kind: str
    notified_on: Optional[str] = None
    birth_year: Optional[int] = None
    birth_month: Optional[int] = None
    natures_of_control: list[str] = []
    country_registered: Optional[str] = None
    registration_number: Optional[str] = None
    entity_type: EntityType
    screenable: bool = Field(description="False for super-secure PSCs, whose name is withheld")


class CompanyDetails(BaseModel):
    company_number: str
    name: str
    status: Optional[str] = None
    company_type: Optional[str] = None
    date_of_creation: Optional[str] = None
    jurisdiction: Optional[str] = None
    registered_office: Optional[str] = None
    sic_codes: list[str] = []
    has_insolvency_history: bool = False
    has_been_liquidated: bool = False
    accounts_overdue: bool = False
    confirmation_statement_overdue: bool = False
    registered_office_is_in_dispute: bool = False
    undeliverable_registered_office_address: bool = False
    has_super_secure_pscs: bool = False
    officers: list[Officer] = []
    pscs: list[PSC] = []
    resigned_officers_skipped: int = 0
    ceased_pscs_skipped: int = 0


class Exemption(BaseModel):
    exemption_type: str
    exempt_from: Optional[str] = None
    exempt_to: Optional[str] = None
    active: bool


class ExemptionsResult(BaseModel):
    company_number: str
    exemptions: list[Exemption] = []
    psc_exempt: bool = Field(description="True if an active exemption removes the duty to report PSCs")


class PSCStatement(BaseModel):
    statement: str
    notified_on: Optional[str] = None
    ceased_on: Optional[str] = None


class PSCStatementsResult(BaseModel):
    company_number: str
    active_statements: list[PSCStatement] = []
    ceased_statements: int = 0


# ---------------------------------------------------------------- risk and report

class RiskReason(BaseModel):
    rule: str
    description: str
    effect: str = Field(description="e.g. '+20 points' or 'sets HIGH'")
    evidence: str


class RiskResult(BaseModel):
    rating: Rating
    points: int
    reasons: list[RiskReason]


class DataVersions(BaseModel):
    sanctions_loaded_at: Optional[str] = None
    sanctions_data_as_of: Optional[str] = None
    sanctions_data_age_days: Optional[float] = None
    sanctions_data_stale: bool = False
    lists_screened: list[str] = []
    lists_config_mismatch: bool = Field(False, description="config.toml lists differ from those loaded")
    companies_house_fetched_at: str


class KYBReport(BaseModel):
    run_id: Optional[int] = None
    input: str
    generated_at: str
    company: Optional[CompanyDetails] = None
    exemptions: Optional[ExemptionsResult] = None
    psc_statements: Optional[PSCStatementsResult] = None
    sanctions_results: list[SanctionsResult] = []
    screened_by_code: list[str] = Field([], description="parties the agent skipped, screened automatically")
    errors: list[str] = []
    risk: RiskResult
    data_versions: DataVersions
    narrative: str
