#!/usr/bin/env python

import asyncio
import json
import os
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlencode
from urllib.request import Request, urlopen

report_dir_glob = os.path.abspath("reports")

RELEASE_HISTORY_QUERY_URL = (
    "https://services-eu1.arcgis.com/6qJmARkS2dt2IjVA/arcgis/rest/services/"
    "COR_RO_RSW_MainData_PROD_View/FeatureServer/5/query"
)
BATHING_SITES = (
    "DYMCHURCH",
    "FOLKESTONE",
    "HYTHE",
    "SANDGATE GRANVILLE PARADE",
    "SEABROOK",
    "ST MARGARETS BAY",
    "ST MARYS BAY (KENT)"
)

STATUS_RANK = {
    "Under Review": 4,
    "Genuine": 3,
    "Potential": 2,
    "Ended": 1,
    "Not Genuine": 0,
    "": 0,
    None: 0,    
}

IMPACT_RANK = {
    "Impacted": 3,
    "Possibly Impacted": 2,
    "Not Impacted": 1,
    "Not Applicable": 0,
    "": 0,
    None: 0,
}


def format_timestamp(timestamp_ms):
    return datetime.fromtimestamp(
        timestamp_ms / 1000, tz=timezone.utc
    ).strftime("%d/%m/%Y %H:%M:%S GMT")


def fetch_release_records(start_date, end_date):
    site_values = ", ".join(
        "'" + site.replace("'", "''") + "'" for site in BATHING_SITES
    )
    end_exclusive = end_date + timedelta(days=1)
    where = (
        f"BathingSite IN ({site_values}) "
        f"AND Start >= TIMESTAMP '{start_date:%Y-%m-%d} 00:00:00' "
        f"AND Start < TIMESTAMP '{end_exclusive:%Y-%m-%d} 00:00:00'"
    )

    params = {
        "where": where,
        "outFields": (
            "Status,Start,End_,Outfall,BathingSite,Impact_Status"
        ),
        "orderByFields": "Start DESC",
        "resultRecordCount": 1000,
        "returnGeometry": "false",
        "f": "json",
    }

    records = []
    offset = 0
    while True:
        params["resultOffset"] = offset
        request = Request(
            f"{RELEASE_HISTORY_QUERY_URL}?{urlencode(params)}",
            headers={"User-Agent": "sewage-monitor/1.0"},
        )
        with urlopen(request, timeout=30) as response:
            payload = json.load(response)

        if "error" in payload:
            raise RuntimeError(f"Southern Water data query failed: {payload['error']}")

        features = payload.get("features")
        if not isinstance(features, list):
            raise RuntimeError("Southern Water response did not contain a features list")

        for feature in features:
            attributes = feature.get("attributes") or {}
            start_ms = attributes.get("Start")
            if start_ms is None:
                continue

            end_ms = attributes.get("End_")
            records.append({
                "Outfall": attributes.get("Outfall"),
                "Status": attributes.get("Status"),
                "Start": format_timestamp(start_ms),
                "End": format_timestamp(end_ms) if end_ms is not None else None,
                "BathingWater": attributes.get("BathingSite"),
                "ImpactStatus": attributes.get("Impact_Status"),
            })

        if not payload.get("exceededTransferLimit"):
            break
        if not features:
            raise RuntimeError("Southern Water query pagination returned no records")
        offset += len(features)

    return records


def consolidate_records(records):
    grouped = {}

    for record in records:
        start_str = record["Start"]
        if not start_str:
            continue

        start_dt = datetime.strptime(
            start_str, "%d/%m/%Y %H:%M:%S GMT"
        ).replace(tzinfo=timezone.utc)
        date_key = start_dt.strftime("%Y-%m-%d")
        bathing_water = record["BathingWater"]
        key = (bathing_water, date_key)
        end_str = record["End"]

        if key not in grouped:
            grouped[key] = {
                "Bathing Water": bathing_water,
                "Date": date_key,
                "Earliest Start": start_str,
                "Latest End": end_str,
                "Outfalls": {record["Outfall"]},
                "Statuses": {record["Status"]},
                "ImpactStatuses": {record["ImpactStatus"]},
            }
            continue

        entry = grouped[key]
        if start_str < entry["Earliest Start"]:
            entry["Earliest Start"] = start_str

        if end_str is None:
            entry["Latest End"] = None
        elif entry["Latest End"] is not None and end_str > entry["Latest End"]:
            entry["Latest End"] = end_str

        entry["Outfalls"].add(record["Outfall"])
        entry["Statuses"].add(record["Status"])
        entry["ImpactStatuses"].add(record["ImpactStatus"])

    final = []
    now = datetime.now(timezone.utc)
    for entry in grouped.values():
        start_dt = datetime.strptime(
            entry["Earliest Start"], "%d/%m/%Y %H:%M:%S GMT"
        ).replace(tzinfo=timezone.utc)
        is_ongoing = entry["Latest End"] is None
        end_dt = (
            now
            if is_ongoing
            else datetime.strptime(
                entry["Latest End"], "%d/%m/%Y %H:%M:%S GMT"
            ).replace(tzinfo=timezone.utc)
        )

        duration_seconds = max(0, int((end_dt - start_dt).total_seconds()))
        hours = duration_seconds // 3600
        minutes = (duration_seconds % 3600) // 60
        formatted_duration = f"{hours} hours {minutes} minutes"
        if is_ongoing:
            formatted_duration += " (ongoing)"

        final.append({
            "BathingWater": entry["Bathing Water"],
            "Date": entry["Date"],
            "Start": entry["Earliest Start"],
            "End": entry["Latest End"],
            "TotalDuration": formatted_duration,
            "AffectedOutfalls": ", ".join(sorted(entry["Outfalls"])),
            "Status": max(entry["Statuses"], key=lambda status: STATUS_RANK.get(status, 0)),
            "ImpactStatus": max(
                entry["ImpactStatuses"],
                key=lambda status: IMPACT_RANK.get(status, 0),
            ),
        })

    return final


async def get_data(report_dir=report_dir_glob):
    pathcontains = os.getenv("PWD", "")
    use_days = 3 if "runner" in pathcontains or os.getenv("AWS_LAMBDA_FUNCTION_NAME") else 5
    # use_days = 3 if "runner" in pathcontains else 5
    print(f"Delta days = {use_days}")

    end_date = date.today()
    start_date = end_date - timedelta(days=use_days)
    print(f"Start date: {start_date}")
    print(f"End date: {end_date}")

    records = await asyncio.to_thread(fetch_release_records, start_date, end_date)
    print(f"Fetched {len(records)} release records for {', '.join(BATHING_SITES)}")
    consolidated = consolidate_records(records)

    os.makedirs(report_dir, exist_ok=True)
    json_path = os.path.join(report_dir, "sewage.json")
    with open(json_path, "w", encoding="utf-8") as json_file:
        if consolidated:
            json.dump(consolidated, json_file, indent=2)
        else:
            json.dump(
                {
                    "message": "No spills",
                    "start_date": start_date.isoformat(),
                    "end_date": end_date.isoformat(),
                },
                json_file,
                indent=2,
            )

    print(f"JSON written to {json_path}")


if __name__ == "__main__":
    asyncio.run(get_data())
