import re
from typing import Any, Literal
from pydantic import BaseModel, Field

from app.agents.state import EvidenceItem
from app.agents.synthesizer import ReportClaim, StructuredReport

# Keywords signaling that an evidence document explicitly supersedes, reverses, or overrules an earlier decision/policy
REVERSAL_KEYWORDS = {
    "reverse", "reverses", "reversed", "reversing",
    "supersede", "supersedes", "superseded", "superseding",
    "overrule", "overrules", "overruled", "overruling",
    "overturn", "overturns", "overturned", "overturning",
    "repeal", "repeals", "repealed", "repealing",
    "replace", "replaces", "replaced", "replacing",
    "void", "voids", "voided", "voiding",
    "amend", "amends", "amended", "amending",
}

# Tokens indicating current / present validity assertion
CURRENT_TERMS = {
    "today", "now", "currently", "current", "presently", "at present",
    "present-day", "currently in effect", "still in effect", "remains in effect",
    "in effect today", "effective today", "active rule", "active policy",
    "as of today", "applies today", "applies now", "as of now",
    "still applies", "still governs", "remains good law", "remains the law",
    "continues to govern",
}

# Tokens indicating historical context assertion
HISTORICAL_TERMS = {
    "previously", "historically", "formerly", "former", "prior to",
    "earlier", "was established", "original", "originally",
    "under the old", "past rule", "past policy", "was the rule",
    "at the time", "back in", "initially",
}

# Terms indicating a claim states a decision/policy reversal, overruling, or cessation
REVERSAL_CLAIM_TERMS = {
    "overrule", "overrules", "overruled", "overruling",
    "reverse", "reverses", "reversed", "reversing",
    "supersede", "supersedes", "superseded", "superseding",
    "overturn", "overturns", "overturned", "overturning",
    "repeal", "repeals", "repealed", "repealing",
    "replace", "replaces", "replaced", "replacing",
    "no longer", "not defer", "does not defer", "do not defer",
    "no longer applies", "no longer defer", "no longer in effect",
    "ended", "ends", "ending", "struck down", "abandoned",
}

YEAR_PATTERN = re.compile(r"\b(19\d{2}|20\d{2})\b")


def _compile_terms_pattern(terms: set[str]) -> re.Pattern[str]:
    ordered = sorted(terms, key=len, reverse=True)
    return re.compile(r"\b(?:" + "|".join(re.escape(t) for t in ordered) + r")\b")


_CURRENT_TERMS_PATTERN = _compile_terms_pattern(CURRENT_TERMS)
_HISTORICAL_TERMS_PATTERN = _compile_terms_pattern(HISTORICAL_TERMS)
_REVERSAL_KEYWORDS_PATTERN = _compile_terms_pattern(REVERSAL_KEYWORDS)
_REVERSAL_CLAIM_PATTERN = _compile_terms_pattern(REVERSAL_CLAIM_TERMS)

_NEGATED_REVERSAL_PATTERN = re.compile(
    r"\b(?:not|never|no|without|\w+n't|fail(?:ed|s)?\s+to|refus(?:ed|es|e)?\s+to)\s+"
    r"(?:actually\s+|expressly\s+|really\s+|be\s+)?"
    r"(?:overrule|overrules|overruled|overruling|"
    r"reverse|reverses|reversed|reversing|"
    r"supersede|supersedes|superseded|superseding|"
    r"overturn|overturns|overturned|overturning|"
    r"repeal|repeals|repealed|repealing|"
    r"replace|replaces|replaced|replacing|"
    r"end|ended|ends|ending)\b"
)

_OLD_RULE_STILL_VALID_PATTERN = re.compile(
    r"\b(?:still\s+applies|still\s+governs|still\s+in\s+effect|remains\s+in\s+effect|"
    r"remains\s+good\s+law|remains\s+the\s+law|continues\s+to\s+govern|continues\s+to\s+apply|"
    r"is\s+still\s+controlling)\b"
)


def _is_claim_stating_reversal(claim_text_lower: str) -> bool:
    """Returns True only if the claim affirms a reversal/cessation rather than negating it
    or asserting that the superseded rule still governs today.
    """
    if _OLD_RULE_STILL_VALID_PATTERN.search(claim_text_lower):
        return False
    cleaned = _NEGATED_REVERSAL_PATTERN.sub(" ", claim_text_lower)
    return bool(_REVERSAL_CLAIM_PATTERN.search(cleaned))


class ClaimVerificationStatus(BaseModel):
    """Detailed verification record for an individual report claim."""
    claim_text: str
    is_grounded: bool
    status: Literal["verified", "unsupported", "source_unavailable"] = "unsupported"
    evidence_ids: list[str]
    trust_level: str  # "trusted", "untrusted", "missing", "unavailable", or "temporal_conflict"
    notes: str
    unavailable_reason: str | None = None
    supporting_passage: str | None = None
    page_number: int | None = None
    section: str | None = None
    temporal_validity: Literal["valid", "superseded_version", "date_mismatch", "unspecified"] = "unspecified"


class VerificationResult(BaseModel):
    """Holistic verification audit of a synthesized research report."""
    total_claims: int
    grounded_claims_count: int
    grounding_score: float | None = None  # 0.0 to 1.0, or None when no checkable claims exist
    passed: bool
    reason: str | None = None
    claim_details: list[ClaimVerificationStatus] = Field(default_factory=list)
    unsupported_claims: list[str] = Field(default_factory=list)
    source_unavailable_claims: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    temporal_conflicts_count: int = 0


class Verifier:
    """Rigorous factual verification engine checking claims against empirical evidence items.
    
    Includes Temporal Lineage & Supersession Detection to ensure claims do not cite
    outdated, reversed, or overruled document versions as current reality.
    """

    def __init__(self, min_grounding_score: float = 0.8):
        self.min_grounding_score = min_grounding_score

    def _extract_years(self, text: str) -> set[int]:
        """Extracts 4-digit calendar years from text."""
        return {int(y) for y in YEAR_PATTERN.findall(text)}

    @staticmethod
    def _find_supporting_passage(
        claim_text: str,
        evidence_items: list[EvidenceItem],
    ) -> tuple[str | None, int | None, str | None]:
        """Finds the exact passage (and page/section if available) supporting a claim."""
        stopwords = {
            "the", "and", "for", "with", "that", "this", "from", "are", "was", "were",
            "has", "have", "had", "been", "being", "into", "about", "what", "which",
            "when", "where", "who", "how", "now", "all", "its", "their", "they",
        }
        claim_tokens = {
            t for t in re.findall(r"[a-z0-9]{2,}", claim_text.lower()) if t not in stopwords
        }
        if not claim_tokens:
            claim_tokens = set(re.findall(r"[a-z0-9]+", claim_text.lower()))

        best_score = 0.0
        best_passage: str | None = None
        best_page: int | None = None
        best_section: str | None = None

        for ev in evidence_items:
            chunks: list[tuple[int | None, str]] = []
            if ev.pages:
                for p in ev.pages:
                    p_num = p.get("page")
                    p_text = (p.get("text") or "").strip()
                    if p_text:
                        chunks.append((p_num, p_text))
            elif ev.excerpt and ev.excerpt.strip():
                chunks.append((None, ev.excerpt.strip()))

            for page_num, block_text in chunks:
                current_section: str | None = None
                for raw_line in block_text.splitlines():
                    line = raw_line.strip()
                    if not line:
                        continue
                    heading_match = re.match(r"^#{1,6}\s+(.+)$", line)
                    if heading_match:
                        current_section = heading_match.group(1).strip()
                        continue
                    sec_match = re.match(r"^(Section\s+[A-Za-z0-9.]+[:\s-].+)$", line, re.IGNORECASE)
                    if sec_match and len(line) < 100:
                        current_section = sec_match.group(1).strip()

                    # Split paragraph/line into sentence-level candidate passages, protecting abbreviations
                    protected_line = re.sub(
                        r"\b(v|vs|U\.S|No|Inc|Corp|Ltd|Co|Dr|Mr|Mrs|Ms|Prof|Jr|Sr|et al|e\.g|i\.e|Fig|Sec|Art)\.",
                        lambda m: m.group(0)[:-1] + "\x00",
                        line,
                        flags=re.IGNORECASE,
                    )
                    sentences = [
                        s.replace("\x00", ".").strip()
                        for s in re.split(r"(?<=[.!?])\s+", protected_line)
                        if s.strip()
                    ]
                    for sent in sentences:
                        sent_tokens = set(re.findall(r"[a-z0-9]{2,}", sent.lower()))
                        shared = claim_tokens & sent_tokens
                        if not shared:
                            continue
                        score = len(shared) / max(1, len(claim_tokens))
                        if score > best_score:
                            best_score = score
                            best_passage = sent
                            best_page = page_num
                            best_section = current_section

        if best_passage and best_score >= 0.2:
            return best_passage, best_page, best_section
        return None, None, None

    def _build_supersession_graph(self, evidence: list[EvidenceItem]) -> dict[str, str]:
        """Builds a mapping of superseded_evidence_id -> superseding_evidence_id.
        
        Detects if an evidence item explicitly reverses, supersedes, or overrules another.
        """
        superseded_map: dict[str, str] = {}
        
        reversal_items = []
        for ev in evidence:
            full_text = f"{getattr(ev, 'title', '') or ''} {ev.excerpt}".lower()
            if _REVERSAL_KEYWORDS_PATTERN.search(full_text):
                reversal_items.append((ev, full_text))

        for rev_ev, rev_text in reversal_items:
            rev_years = self._extract_years(rev_text)
            max_rev_year = max(rev_years) if rev_years else 9999

            for other_ev in evidence:
                if other_ev.id == rev_ev.id:
                    continue
                
                other_text = f"{getattr(other_ev, 'title', '') or ''} {other_ev.excerpt}".lower()
                other_years = self._extract_years(other_text)
                max_other_year = max(other_years) if other_years else 0
                min_other_year = min(other_years) if other_years else 0

                # Check if other_ev itself discusses the reversal in a contemporary or newer year;
                # an evidence document reporting the reversal is NOT an obsolete/superseded document!
                other_has_reversal = bool(_REVERSAL_KEYWORDS_PATTERN.search(other_text))
                if other_has_reversal and max_other_year >= max_rev_year:
                    continue

                # Check if the reversal text explicitly references keywords/identifiers from the other doc
                other_tokens = set(re.findall(r"\b[a-zA-Z0-9_-]{3,}\b", other_text))
                stopwords = {
                    "the", "and", "for", "with", "all", "must", "from", "this", "that",
                    "working", "rules", "policy", "court", "decision", "under", "case", "law",
                }
                meaningful_other_tokens = other_tokens - stopwords
                
                matches = [t for t in meaningful_other_tokens if t in rev_text]
                
                # Check for significant identifier overlap and older year or explicit supersession
                is_older = (max_other_year < max_rev_year) if (other_years and rev_years) else True
                if len(matches) >= 2 and is_older and not other_has_reversal:
                    superseded_map[other_ev.id] = rev_ev.id
                elif other_years and rev_years and max_other_year < max_rev_year and not other_has_reversal:
                    overlap_topic = len(set(rev_text.split()).intersection(set(other_text.split())))
                    if overlap_topic >= 5:
                        superseded_map[other_ev.id] = rev_ev.id

        return superseded_map

    def verify(
        self,
        report: StructuredReport,
        evidence: list[EvidenceItem],
    ) -> VerificationResult:
        """Audits every claim in the report against the verified evidence repository."""
        evidence_map = {ev.id: ev for ev in evidence}
        details: list[ClaimVerificationStatus] = []
        unsupported: list[str] = []
        source_unavailable_claims: list[str] = []
        warnings: list[str] = []

        # Build supersession/temporal precedence graph (only over available evidence)
        available_for_graph = [ev for ev in evidence if ev.source_status == "ok" and ev.excerpt.strip()]
        superseded_map = self._build_supersession_graph(available_for_graph)

        report_header_text = f"{report.title} {report.executive_summary}".lower()
        report_header_years = self._extract_years(report_header_text)
        report_header_has_current = bool(_CURRENT_TERMS_PATTERN.search(report_header_text))
        report_header_has_historical = bool(_HISTORICAL_TERMS_PATTERN.search(report_header_text))

        grounded_count = 0
        temporal_conflicts_count = 0

        for claim in report.claims:
            claim_text_lower = claim.text.lower()

            # 1. Check if evidence IDs exist
            valid_evs = [evidence_map[eid] for eid in claim.evidence_ids if eid in evidence_map]

            if not claim.evidence_ids or not valid_evs:
                # Completely ungrounded claim!
                details.append(
                    ClaimVerificationStatus(
                        claim_text=claim.text,
                        is_grounded=False,
                        status="unsupported",
                        evidence_ids=claim.evidence_ids,
                        trust_level="missing",
                        notes="No supporting empirical evidence found in run history.",
                        temporal_validity="unspecified",
                    )
                )
                unsupported.append(claim.text)
                continue

            # 1b. Check source availability (empty file, no text layer, corrupted, paywall/error)
            available_evs = [ev for ev in valid_evs if ev.source_status == "ok" and ev.excerpt.strip()]
            unavailable_evs = [ev for ev in valid_evs if ev not in available_evs]
            if not available_evs:
                reason = unavailable_evs[0].unavailable_reason or "source content is empty or unreadable"
                details.append(
                    ClaimVerificationStatus(
                        claim_text=claim.text,
                        is_grounded=False,
                        status="source_unavailable",
                        evidence_ids=claim.evidence_ids,
                        trust_level="unavailable",
                        unavailable_reason=reason,
                        notes=f"Source unavailable: {reason}.",
                        temporal_validity="unspecified",
                    )
                )
                source_unavailable_claims.append(claim.text)
                warn = f"Source unavailable for claim ({reason})."
                if warn not in warnings:
                    warnings.append(warn)
                continue

            valid_evs = available_evs

            # 2. Check source trust levels
            untrusted_evs = [ev for ev in valid_evs if ev.trust_level == "untrusted"]
            if untrusted_evs:
                warning_msg = "Claims incorporate findings from external untrusted source(s)."
                if warning_msg not in warnings:
                    warnings.append(warning_msg)

            # 3. Check token overlap / grounding heuristic
            claim_tokens = set(claim_text_lower.split())
            evidence_tokens = set()
            for ev in valid_evs:
                evidence_tokens.update(ev.excerpt.lower().split())

            overlap = claim_tokens.intersection(evidence_tokens)
            overlap_ratio = len(overlap) / max(1, len(claim_tokens))

            # If token overlap is insufficient, mark as ungrounded
            if overlap_ratio < 0.2:
                details.append(
                    ClaimVerificationStatus(
                        claim_text=claim.text,
                        is_grounded=False,
                        status="unsupported",
                        evidence_ids=claim.evidence_ids,
                        trust_level="missing",
                        notes=f"Cited evidence has insufficient factual overlap ({overlap_ratio:.0%}).",
                        temporal_validity="unspecified",
                    )
                )
                unsupported.append(claim.text)
                continue

            # 4. TEMPORAL ACCURACY & VERSION AUDIT (CJ's Challenge)
            claim_years = self._extract_years(claim.text)
            has_current_marker = bool(_CURRENT_TERMS_PATTERN.search(claim_text_lower))
            has_historical_marker = bool(_HISTORICAL_TERMS_PATTERN.search(claim_text_lower)) or bool(claim_years)
            is_stating_reversal = _is_claim_stating_reversal(claim_text_lower)
            asserts_old_rule_still_valid = bool(_OLD_RULE_STILL_VALID_PATTERN.search(claim_text_lower))
            negates_reversal = bool(_NEGATED_REVERSAL_PATTERN.search(claim_text_lower))

            # Check if any cited evidence is superseded
            superseded_citation = None
            for ev in valid_evs:
                if ev.id in superseded_map:
                    superseded_citation = (ev.id, superseded_map[ev.id])
                    break

            # Also catch claims asserting a superseded rule still governs or denying reversal while citing reversal evidence
            reversal_evidence_cited = next(
                (
                    ev.id for ev in valid_evs
                    if ev.id in superseded_map.values()
                    or _REVERSAL_KEYWORDS_PATTERN.search(f"{getattr(ev, 'title', '') or ''} {ev.excerpt}".lower())
                ),
                None,
            )
            if not superseded_citation and reversal_evidence_cited and not is_stating_reversal and (
                asserts_old_rule_still_valid or (negates_reversal and has_current_marker)
            ):
                temporal_conflicts_count += 1
                err_msg = (
                    f"Temporal violation: Claim asserts that a reversed rule still governs today or denies "
                    f"reversal, contradicting cited evidence ({reversal_evidence_cited})."
                )
                details.append(
                    ClaimVerificationStatus(
                        claim_text=claim.text,
                        is_grounded=False,
                        evidence_ids=claim.evidence_ids,
                        trust_level="temporal_conflict",
                        notes=err_msg,
                        temporal_validity="superseded_version",
                    )
                )
                unsupported.append(claim.text)
                warn = f"Temporal violation: Claim asserts superseded rule still applies against reversal evidence ({reversal_evidence_cited})."
                if warn not in warnings:
                    warnings.append(warn)
                continue

            if superseded_citation:
                outdated_id, newer_id = superseded_citation
                outdated_ev = evidence_map[outdated_id]
                newer_ev = evidence_map.get(newer_id)
                outdated_years = self._extract_years(f"{getattr(outdated_ev, 'title', '') or ''} {outdated_ev.excerpt}")
                newer_years = self._extract_years(
                    f"{getattr(newer_ev, 'title', '') or ''} {newer_ev.excerpt}"
                ) if newer_ev else set()

                max_outdated_year = max(outdated_years) if outdated_years else 0
                max_newer_year = max(newer_years) if newer_years else 0
                superseding_year = max_newer_year if max_newer_year > max_outdated_year else None

                # Check if claim explicitly references a year earlier than the superseding decision (or matching outdated doc)
                has_post_supersession_year = superseding_year is not None and any(y >= superseding_year for y in claim_years)
                mentions_outdated_year = (
                    bool(claim_years and outdated_years and claim_years.intersection(outdated_years))
                    and not has_post_supersession_year
                )
                if claim_years and superseding_year is not None:
                    claim_year_before_supersession = (
                        any(y < superseding_year for y in claim_years)
                        and not has_post_supersession_year
                    )
                else:
                    claim_year_before_supersession = bool(claim_years)

                # Check if the overall report frames the analysis in a past historical period prior to supersession
                if report_header_years and superseding_year is not None:
                    report_year_before_supersession = (
                        any(y < superseding_year for y in report_header_years)
                        and not any(y >= superseding_year for y in report_header_years)
                    )
                else:
                    report_year_before_supersession = bool(report_header_years)

                report_is_historical = (
                    (report_year_before_supersession or report_header_has_historical)
                    and not report_header_has_current
                )

                is_valid_historical = (
                    mentions_outdated_year
                    or claim_year_before_supersession
                    or (bool(_HISTORICAL_TERMS_PATTERN.search(claim_text_lower)) and not has_current_marker)
                    or (report_is_historical and not has_current_marker)
                )

                # A claim is flagged ONLY when it asserts the superseded rule as currently in force,
                # or cites the superseded document as authority for a current claim without stating the reversal.
                # A claim framed historically (prior to supersession) or correctly stating the reversal MUST pass.
                if (has_current_marker or not is_valid_historical) and not is_stating_reversal:
                    temporal_conflicts_count += 1
                    err_msg = (
                        f"Temporal violation: Claim asserts current rule/status, but cites an obsolete/superseded "
                        f"version ({outdated_id}) that was reversed by newer evidence ({newer_id}). "
                        f"Working link alone is invalid for superseded version."
                    )
                    details.append(
                        ClaimVerificationStatus(
                            claim_text=claim.text,
                            is_grounded=False,
                            evidence_ids=claim.evidence_ids,
                            trust_level="temporal_conflict",
                            notes=err_msg,
                            temporal_validity="superseded_version",
                        )
                    )
                    unsupported.append(claim.text)
                    warn = f"Temporal violation: Claim drawn from outdated/reversed document version ({outdated_id})."
                    if warn not in warnings:
                        warnings.append(warn)
                    continue
                else:
                    # Valid historical attribution or claim accurately stating the reversal
                    passage, page_num, section_name = self._find_supporting_passage(claim.text, valid_evs)
                    if not passage:
                        details.append(
                            ClaimVerificationStatus(
                                claim_text=claim.text,
                                is_grounded=False,
                                status="unsupported",
                                evidence_ids=claim.evidence_ids,
                                trust_level="missing",
                                notes="No specific supporting passage could be isolated in cited evidence.",
                                temporal_validity="unspecified",
                            )
                        )
                        unsupported.append(claim.text)
                        continue
                    grounded_count += 1
                    details.append(
                        ClaimVerificationStatus(
                            claim_text=claim.text,
                            is_grounded=True,
                            status="verified",
                            evidence_ids=claim.evidence_ids,
                            trust_level="untrusted" if untrusted_evs else "trusted",
                            supporting_passage=passage,
                            page_number=page_num,
                            section=section_name,
                            notes=f"Grounded claim accurately citing evidence in proper temporal context. Lexical overlap: {overlap_ratio:.0%}",
                            temporal_validity="valid",
                        )
                    )
                    continue

            # 5. Check for Date Attribution Mismatch
            ev_years = set()
            for ev in valid_evs:
                ev_years.update(self._extract_years(f"{getattr(ev, 'title', '') or ''} {ev.excerpt}"))

            temporal_validity: Literal["valid", "superseded_version", "date_mismatch", "unspecified"] = "valid"
            if claim_years and ev_years and not claim_years.intersection(ev_years):
                temporal_validity = "date_mismatch"
                warn = f"Date attribution notice: Claim cites years {sorted(claim_years)} but cited evidence contains years {sorted(ev_years)}."
                if warn not in warnings:
                    warnings.append(warn)

            passage, page_num, section_name = self._find_supporting_passage(claim.text, valid_evs)
            if not passage:
                details.append(
                    ClaimVerificationStatus(
                        claim_text=claim.text,
                        is_grounded=False,
                        status="unsupported",
                        evidence_ids=claim.evidence_ids,
                        trust_level="missing",
                        notes="No specific supporting passage could be isolated in cited evidence.",
                        temporal_validity="unspecified",
                    )
                )
                unsupported.append(claim.text)
                continue

            grounded_count += 1
            details.append(
                ClaimVerificationStatus(
                    claim_text=claim.text,
                    is_grounded=True,
                    status="verified",
                    evidence_ids=claim.evidence_ids,
                    trust_level="untrusted" if untrusted_evs else "trusted",
                    supporting_passage=passage,
                    page_number=page_num,
                    section=section_name,
                    notes=f"Grounded with {len(valid_evs)} citation(s). Lexical overlap: {overlap_ratio:.0%}",
                    temporal_validity=temporal_validity,
                )
            )

        total_claims = len(report.claims)
        if total_claims == 0 or not evidence:
            reason = "No claims to verify" if total_claims == 0 else "No empirical evidence to verify"
            if reason not in warnings:
                warnings.append(reason)
            return VerificationResult(
                total_claims=total_claims,
                grounded_claims_count=0,
                grounding_score=0.0,
                passed=False,
                reason=reason,
                claim_details=details,
                unsupported_claims=unsupported,
                source_unavailable_claims=source_unavailable_claims,
                warnings=warnings,
                temporal_conflicts_count=temporal_conflicts_count,
            )

        checkable_claims = total_claims - len(source_unavailable_claims)
        if checkable_claims == 0:
            grounding_score: float | None = None
            passed = False
        else:
            grounding_score = round(grounded_count / checkable_claims, 2)
            passed = (
                (grounding_score >= self.min_grounding_score)
                and (len(unsupported) == 0)
                and (len(source_unavailable_claims) == 0)
            )

        return VerificationResult(
            total_claims=total_claims,
            grounded_claims_count=grounded_count,
            grounding_score=grounding_score,
            passed=passed,
            claim_details=details,
            unsupported_claims=unsupported,
            source_unavailable_claims=source_unavailable_claims,
            warnings=warnings,
            temporal_conflicts_count=temporal_conflicts_count,
        )
