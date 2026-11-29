from pathlib import PurePosixPath, PureWindowsPath
import re

from app.agents.state import EvidenceItem
from app.agents.synthesizer import StructuredReport
from app.agents.verifier import VerificationResult


class ReportExporter:
    """Formats structured research reports and verification audits into clean, citable Markdown."""

    @staticmethod
    def _format_source_display(source_url: str | None, tool_name: str) -> str:
        """Formats a source URL or local file path (showing only the basename for local files)."""
        if not source_url:
            return f"`{tool_name}`"
        if source_url.startswith(("http://", "https://")):
            return source_url
        if "\\" in source_url or (len(source_url) >= 2 and source_url[1] == ":"):
            return PureWindowsPath(source_url).name or source_url
        return PurePosixPath(source_url).name or source_url

    @staticmethod
    def _format_audit_line(verification: VerificationResult) -> str:
        """Formats the Audit Status / Grounding Score summary line."""
        status_badge = "VERIFIED" if verification.passed else "UNVERIFIED"
        unavail_count = len(verification.source_unavailable_claims)
        if verification.grounding_score is None:
            noun = "claim" if unavail_count == 1 else "claims"
            return (
                f"> **Audit Status:** {status_badge} | "
                f"**Grounding Score:** N/A ({unavail_count} {noun} source unavailable)"
            )
        if unavail_count > 0:
            return (
                f"> **Audit Status:** {status_badge} | "
                f"**Grounding Score:** {verification.grounding_score:.0%} "
                f"({verification.grounded_claims_count} verified, "
                f"{len(verification.unsupported_claims)} unsupported, {unavail_count} unavailable)"
            )
        return f"> **Audit Status:** {status_badge} | **Grounding Score:** {verification.grounding_score:.0%}"

    @staticmethod
    def _sanitize_excerpt(text: str | None) -> str:
        """Removes relative anchor links (e.g. Wikipedia #cite_note-1), markdown headings, and normalizes whitespace."""
        if not text:
            return ""
        cleaned = re.sub(r"\[\[\d+\]\]\(#[^)]*\)", "", text)
        cleaned = re.sub(r"\[\d+\]\(#[^)]*\)", "", cleaned)
        cleaned = re.sub(r"\[([^\]]+)\]\(#[^)]*\)", r"\1", cleaned)
        cleaned = re.sub(r"<a\b[^>]*href=[\"']#[^\"']*[\"'][^>]*>.*?</a>", "", cleaned, flags=re.IGNORECASE | re.DOTALL)
        cleaned = re.sub(r"(?m)^[ \t]*#{1,6}[ \t]+", "", cleaned)
        cleaned = re.sub(r"\s#{2,6}[ \t]+", " ", cleaned)
        return re.sub(r"\s+", " ", cleaned).strip()

    @staticmethod
    def _inject_inline_citations(
        raw_text: str,
        report: StructuredReport,
        evidence: list[EvidenceItem],
        get_citation_num,
    ) -> str:
        """Ensures inline [1], [2] citations appear in raw_final_report when missing."""
        if not evidence:
            return raw_text

        # Check outside fenced code blocks if plausible [1..N] citations already exist
        non_code_lines: list[str] = []
        in_fence = False
        for line in raw_text.splitlines():
            s = line.strip()
            if s.startswith("```") or s.startswith("~~~"):
                in_fence = not in_fence
                continue
            if not in_fence:
                non_code_lines.append(line)
        existing_nums = [int(n) for n in re.findall(r"\[(\d+)\]", "\n".join(non_code_lines))]
        if any(1 <= n <= len(evidence) for n in existing_nums):
            return raw_text

        valid_ids = {ev.id for ev in evidence}

        # Map each evidence item to its citation number and keywords
        ev_entries: list[tuple[int, set[str]]] = []
        for ev in evidence:
            num = get_citation_num(ev.id)
            words = {w for w in re.findall(r"[a-z0-9]{4,}", f"{ev.title or ''} {ev.excerpt}".lower())}
            ev_entries.append((num, words))

        # Also use synthesized claims' evidence_ids if available (only valid IDs)
        claim_cites: list[tuple[set[str], list[int]]] = []
        for claim in (report.claims or []):
            valid_claim_ids = [eid for eid in (claim.evidence_ids or []) if eid in valid_ids]
            if valid_claim_ids:
                c_words = {w for w in re.findall(r"[a-z0-9]{4,}", claim.text.lower())}
                nums = [get_citation_num(eid) for eid in valid_claim_ids]
                if nums:
                    claim_cites.append((c_words, nums))

        out_lines: list[str] = []
        in_code_fence = False
        for line in raw_text.splitlines():
            stripped = line.strip()
            if stripped.startswith("```") or stripped.startswith("~~~"):
                in_code_fence = not in_code_fence
                out_lines.append(line)
                continue
            # Skip lines inside fenced code blocks, headings, empty lines, tables, hrs, blockquotes
            if (
                in_code_fence
                or not stripped
                or stripped.startswith("#")
                or stripped.startswith("|")
                or stripped.startswith("---")
                or stripped.startswith(">")
                or len(stripped) < 40
            ):
                out_lines.append(line)
                continue

            line_words = {w for w in re.findall(r"[a-z0-9]{4,}", stripped.lower())}
            best_nums: list[int] = []

            best_overlap = 0
            for c_words, nums in claim_cites:
                overlap = len(line_words & c_words)
                if overlap > best_overlap and overlap >= 2:
                    best_overlap = overlap
                    best_nums = nums

            if not best_nums:
                scored = [(len(line_words & e_words), num) for num, e_words in ev_entries]
                scored.sort(reverse=True)
                if scored and scored[0][0] >= 2:
                    best_nums = [scored[0][1]]

            if best_nums:
                cite_str = " ".join(f"[{n}]" for n in dict.fromkeys(best_nums))
                out_lines.append(f"{line} {cite_str}")
            else:
                out_lines.append(line)

        return "\n".join(out_lines)

    @staticmethod
    def to_markdown(
        report: StructuredReport,
        verification: VerificationResult | None = None,
        evidence: list[EvidenceItem] | None = None,
        raw_final_report: str | None = None,
    ) -> str:
        """Converts structured report into GitHub Flavored Markdown with citations and bibliography."""
        evidence_map = {ev.id: ev for ev in (evidence or [])}
        citation_index: dict[str, int] = {}
        ordered_sources: list[EvidenceItem] = []

        def get_citation_num(ev_id: str) -> int:
            if ev_id not in citation_index:
                citation_index[ev_id] = len(citation_index) + 1
                if ev_id in evidence_map:
                    ordered_sources.append(evidence_map[ev_id])
            return citation_index[ev_id]

        if raw_final_report and len(raw_final_report.strip()) > 30:
            body_text = ReportExporter._inject_inline_citations(
                raw_final_report.strip(),
                report,
                evidence or [],
                get_citation_num,
            )
            lines = [
                body_text,
                "",
            ]
            if verification:
                lines.extend([
                    "---",
                    "## Empirical Verification & Grounding Audit",
                    ReportExporter._format_audit_line(verification),
                ])
                if verification.warnings:
                    for w in verification.warnings:
                        lines.append(f"> - *Notice:* {w}")
                lines.append("")
        else:
            lines = [
                f"# {report.title}\n",
                "## Executive Summary",
                report.executive_summary,
                "",
            ]

            # Audit Summary Badge
            if verification:
                lines.extend([
                    ReportExporter._format_audit_line(verification),
                ])
                if verification.warnings:
                    for w in verification.warnings:
                        lines.append(f"> - *Notice:* {w}")
                lines.append("")

            # Claims & Findings
            lines.append("## Key Findings & Empirical Claims")
            if not report.claims:
                lines.append("No empirical claims collected.")
            else:
                detail_by_idx = (
                    verification.claim_details
                    if verification and len(verification.claim_details) == len(report.claims)
                    else []
                )
                for idx, claim in enumerate(report.claims, start=1):
                    detail = detail_by_idx[idx - 1] if detail_by_idx else None
                    if detail and detail.status == "source_unavailable":
                        reason = detail.unavailable_reason or "unreadable source"
                        cites = "".join(f"[{get_citation_num(eid)}]" for eid in claim.evidence_ids if eid in evidence_map)
                        cite_part = f" {cites}" if cites else ""
                        lines.append(f"{idx}. {claim.text}{cite_part} — **source unavailable** ({reason})")
                    elif claim.evidence_ids:
                        valid_ids = [eid for eid in claim.evidence_ids if eid in evidence_map]
                        if valid_ids:
                            cites = "".join(f"[{get_citation_num(eid)}]" for eid in valid_ids)
                            lines.append(f"{idx}. {claim.text} {cites}")
                            if detail and detail.status == "verified" and detail.supporting_passage:
                                loc_parts = []
                                if detail.page_number is not None:
                                    loc_parts.append(f"Page {detail.page_number}")
                                if detail.section:
                                    loc_parts.append(detail.section)
                                loc_str = f" ({', '.join(loc_parts)})" if loc_parts else ""
                                lines.append(f"   > Evidence{loc_str}: \"{detail.supporting_passage}\"")
                        else:
                            lines.append(f"{idx}. {claim.text} **[UNVERIFIED - Missing Evidence]**")
                    else:
                        lines.append(f"{idx}. {claim.text} **[UNVERIFIED - No Citation]**")

            lines.append("")

            # Limitations
            if report.limitations:
                lines.append("## Limitations & Caveats")
                for lim in report.limitations:
                    lines.append(f"- {lim}")
                lines.append("")

            # Conclusion
            lines.append("## Conclusion")
            lines.append(report.conclusion)
            lines.append("")

        # Bibliography & Sources
        sources_to_render = ordered_sources if ordered_sources else (evidence or [])
        if sources_to_render:
            lines.extend([
                "---",
                "## References & Evidence Inventory",
                "| # | Source URL / Tool | Trust Level | Verified Excerpt |",
                "|---|---|---|---|",
            ])
            for idx, ev in enumerate(sources_to_render, start=1):
                num = citation_index.get(ev.id, idx)
                source_display = ReportExporter._format_source_display(ev.source_url, ev.tool_name)
                if ev.source_status == "unavailable":
                    trust_display = "`unavailable`"
                    reason_text = ev.unavailable_reason or "source unreadable"
                    excerpt_display = f"source unavailable: {reason_text}"
                else:
                    trust_display = f"`{ev.trust_level}`"
                    clean_excerpt = ReportExporter._sanitize_excerpt(ev.excerpt)[:150].replace("|", "/")
                    excerpt_display = f"\"{clean_excerpt}\""
                lines.append(f"| [{num}] | {source_display} | {trust_display} | {excerpt_display} |")
            lines.append("")

        return "\n".join(lines)
