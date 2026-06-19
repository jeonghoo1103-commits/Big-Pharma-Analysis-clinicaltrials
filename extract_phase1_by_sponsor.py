import argparse
import csv
import json
import time
from collections import Counter, defaultdict
from typing import Any
from urllib.parse import urlencode
from urllib.request import Request, urlopen


BASE_URL = "https://clinicaltrials.gov/api/v2/studies"
DEFAULT_OUTPUT = "phase1_trials_by_sponsor.csv"
DEFAULT_SUMMARY_OUTPUT = "phase1_summary_by_sponsor.csv"


def as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


def nested_get(data: dict[str, Any], *keys: str, default: Any = "") -> Any:
    current: Any = data
    for key in keys:
        if not isinstance(current, dict):
            return default
        current = current.get(key)
        if current is None:
            return default
    return current


def join_values(values: list[Any], key: str | None = None) -> str:
    items: list[str] = []
    for value in values:
        if key and isinstance(value, dict):
            value = value.get(key)
        if value not in (None, ""):
            items.append(str(value))
    return "; ".join(items)


def fetch_studies_for_sponsor(
    sponsor: str,
    phase_expression: str,
    page_size: int,
    delay_seconds: float,
    max_records: int | None = None,
) -> list[dict[str, Any]]:
    studies: list[dict[str, Any]] = []
    page_token: str | None = None

    while True:
        params = {
            "format": "json",
            "query.spons": sponsor,
            "filter.advanced": phase_expression,
            "pageSize": page_size,
        }
        if page_token:
            params["pageToken"] = page_token

        url = f"{BASE_URL}?{urlencode(params)}"
        request = Request(
            url,
            headers={"User-Agent": "clinicaltrials-phase1-sponsor-extractor/1.0"},
        )
        with urlopen(request, timeout=30) as response:
            payload = json.load(response)

        page_studies = payload.get("studies", [])
        if max_records is None:
            studies.extend(page_studies)
        else:
            remaining = max_records - len(studies)
            studies.extend(page_studies[:remaining])
            if len(studies) >= max_records:
                break

        page_token = payload.get("nextPageToken")

        if not page_token:
            break
        if delay_seconds > 0:
            time.sleep(delay_seconds)

    return studies


def extract_row(study: dict[str, Any], search_sponsor: str) -> dict[str, Any]:
    protocol = study.get("protocolSection", {})
    ident = protocol.get("identificationModule", {})
    status = protocol.get("statusModule", {})
    design = protocol.get("designModule", {})
    sponsor_module = protocol.get("sponsorCollaboratorsModule", {})
    conditions_module = protocol.get("conditionsModule", {})
    arms_module = protocol.get("armsInterventionsModule", {})

    nct_id = ident.get("nctId", "")
    lead_sponsor = sponsor_module.get("leadSponsor", {})
    collaborators = sponsor_module.get("collaborators", [])
    interventions = arms_module.get("interventions", [])

    return {
        "SearchSponsor": search_sponsor,
        "NCTId": nct_id,
        "StudyUrl": f"https://clinicaltrials.gov/study/{nct_id}" if nct_id else "",
        "BriefTitle": ident.get("briefTitle", ""),
        "OfficialTitle": ident.get("officialTitle", ""),
        "OverallStatus": status.get("overallStatus", ""),
        "Phases": join_values(as_list(design.get("phases"))),
        "LeadSponsorName": lead_sponsor.get("name", ""),
        "LeadSponsorClass": lead_sponsor.get("class", ""),
        "Collaborators": join_values(collaborators, "name"),
        "Conditions": join_values(as_list(conditions_module.get("conditions"))),
        "Interventions": join_values(interventions, "name"),
        "EnrollmentCount": nested_get(design, "enrollmentInfo", "count"),
        "StartDate": nested_get(status, "startDateStruct", "date"),
        "PrimaryCompletionDate": nested_get(status, "primaryCompletionDateStruct", "date"),
        "CompletionDate": nested_get(status, "completionDateStruct", "date"),
        "StudyFirstPostDate": nested_get(status, "studyFirstPostDateStruct", "date"),
        "LastUpdatePostDate": nested_get(status, "lastUpdatePostDateStruct", "date"),
    }


def write_csv(path: str, rows: list[dict[str, Any]]) -> None:
    if not rows:
        raise ValueError("No rows to write.")

    with open(path, "w", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)


def write_summary(path: str, rows: list[dict[str, Any]]) -> None:
    by_sponsor = Counter(row["SearchSponsor"] for row in rows)
    by_sponsor_status: dict[str, Counter[str]] = defaultdict(Counter)

    for row in rows:
        by_sponsor_status[row["SearchSponsor"]][row["OverallStatus"]] += 1

    summary_rows: list[dict[str, Any]] = []
    all_statuses = sorted({row["OverallStatus"] for row in rows if row["OverallStatus"]})

    for sponsor, total in sorted(by_sponsor.items()):
        summary = {"SearchSponsor": sponsor, "TotalStudies": total}
        for status in all_statuses:
            summary[status] = by_sponsor_status[sponsor][status]
        summary_rows.append(summary)

    write_csv(path, summary_rows)


def load_sponsors(args: argparse.Namespace) -> list[str]:
    sponsors = list(args.sponsor or [])

    if args.sponsor_file:
        with open(args.sponsor_file, encoding="utf-8-sig") as file:
            sponsors.extend(line.strip() for line in file if line.strip())

    unique_sponsors = []
    seen = set()
    for sponsor in sponsors:
        if sponsor not in seen:
            unique_sponsors.append(sponsor)
            seen.add(sponsor)

    if not unique_sponsors:
        raise ValueError("At least one sponsor is required. Use --sponsor or --sponsor-file.")

    return unique_sponsors


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Extract Phase 1 ClinicalTrials.gov studies by sponsor."
    )
    parser.add_argument(
        "--sponsor",
        action="append",
        help="Sponsor name to search. Repeat this option for multiple sponsors.",
    )
    parser.add_argument(
        "--sponsor-file",
        help="Text file with one sponsor name per line.",
    )
    parser.add_argument(
        "--include-early-phase1",
        action="store_true",
        help="Include EARLY_PHASE1 as well as PHASE1.",
    )
    parser.add_argument(
        "--page-size",
        type=int,
        default=100,
        help="Results per request. ClinicalTrials.gov supports up to 1000.",
    )
    parser.add_argument(
        "--delay-seconds",
        type=float,
        default=0.2,
        help="Delay between paginated API requests.",
    )
    parser.add_argument(
        "--max-records",
        type=int,
        help="Optional per-sponsor record limit, useful for testing.",
    )
    parser.add_argument(
        "--output",
        default=DEFAULT_OUTPUT,
        help=f"Trial-level CSV output path. Default: {DEFAULT_OUTPUT}",
    )
    parser.add_argument(
        "--summary-output",
        default=DEFAULT_SUMMARY_OUTPUT,
        help=f"Summary CSV output path. Default: {DEFAULT_SUMMARY_OUTPUT}",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    sponsors = load_sponsors(args)
    phase_expression = (
        "(AREA[Phase]EARLY_PHASE1 OR AREA[Phase]PHASE1)"
        if args.include_early_phase1
        else "AREA[Phase]PHASE1"
    )

    all_rows: list[dict[str, Any]] = []
    seen_pairs: set[tuple[str, str]] = set()

    for sponsor in sponsors:
        print(f"Fetching sponsor={sponsor!r}, phase_filter={phase_expression!r}...")
        studies = fetch_studies_for_sponsor(
            sponsor=sponsor,
            phase_expression=phase_expression,
            page_size=args.page_size,
            delay_seconds=args.delay_seconds,
            max_records=args.max_records,
        )

        for study in studies:
            row = extract_row(study, sponsor)
            dedupe_key = (row["SearchSponsor"], row["NCTId"])
            if dedupe_key in seen_pairs:
                continue
            seen_pairs.add(dedupe_key)
            all_rows.append(row)

        print(f"  {len(studies)} records fetched.")

    if not all_rows:
        print("No matching studies found.")
        return

    write_csv(args.output, all_rows)
    write_summary(args.summary_output, all_rows)

    print(f"Saved trial-level data: {args.output}")
    print(f"Saved sponsor summary: {args.summary_output}")
    print(f"Total rows: {len(all_rows)}")


if __name__ == "__main__":
    main()
