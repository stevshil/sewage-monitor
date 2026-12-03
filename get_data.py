#!/usr/bin/env python

import asyncio
import logging
from playwright.async_api import Error as PlaywrightError, async_playwright
import os
import sys
import csv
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
    None: 0
}

# ---------------------------------------------------------
# HANDLE COOKIE BANNER (Reject if possible)
# ---------------------------------------------------------
async def handle_cookies(page):
    selectors = [
        'button#onetrust-reject-all-handler',          # explicit reject
        'button[aria-label="Reject all"]',             # aria reject
        'button[title="Reject all"]',                  # title reject
        'button#onetrust-accept-btn-handler',          # fallback accept
    ]

    for sel in selectors:
        try:
            btn = await page.query_selector(sel)
            if btn:
                await btn.click()
                return
        except:
            pass

    # Some pages require opening "Manage Options" first
    try:
        manage = await page.query_selector('button#onetrust-pc-btn-handler')
        if manage:
            await manage.click()
            await page.wait_for_timeout(500)

            reject2 = await page.query_selector('button#onetrust-reject-all-handler')
            if reject2:
                await reject2.click()
    except:
        pass


# ---------------------------------------------------------
# DOWNLOAD CSV FOR ONE SITE
# ---------------------------------------------------------
async def get_sewage(url, download_dir):
    if not os.path.exists(download_dir):
        os.makedirs(download_dir)

    async with async_playwright() as p:
        browser = await p.chromium.launch(
            headless=True,
            # Lambda blocks Chromium's zygote and GPU child-process operations.
            args=[
                "--disable-gpu",
                "--disable-setuid-sandbox",
                "--no-zygote",
            ],
        )
        context = None
        try:
            context = await browser.new_context(accept_downloads=True)

            print(
                "Playwright state before page creation: "
                f"browser_connected={browser.is_connected()}, "
                f"context_closed={context.is_closed()}",
                flush=True,
            )
            try:
                page = await context.new_page()
            except PlaywrightError as error:
                raise RuntimeError(
                    "Could not create Playwright page "
                    f"(browser_connected={browser.is_connected()}, "
                    f"context_closed={context.is_closed()})"
                ) from error
            try:
                print(f"Request URL: {url}", flush=True)
                await page.goto(url)
                print(f"Handling cookie for {page}")
                await handle_cookies(page)

                parsed = urlparse(url)
                params = parse_qs(parsed.query)
                print(f"Got params: {params}")
                outfall_value = params.get("Outfall", [None])[0]
                print(f"Got outfall: {outfall_value}")
                bathing = "SANDGATE GRANVILLE PARADE"

                try:
                    await page.wait_for_selector(
                        'button#onetrust-accept-btn-handler', timeout=20000
                    )
                    await page.click('button#onetrust-accept-btn-handler')
                except:
                    pass

                print("Waiting for page")
                await page.wait_for_timeout(10000)
                await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")

                print("Looking for csv export button")
                buttons = await page.query_selector_all(
                    'button[aria-label="Export table data to CSV"]'
                )
                if not buttons:
                    print(f"No CSV available for {outfall_value}")
                    return None

                print("Downloading data")
                async with page.expect_download() as download_info:
                    await page.click('button[aria-label="Export table data to CSV"]')
                    await page.click('button[aria-label="Continue"]')

                download = await download_info.value
                print(f"Downloaded data: {download}")

                filename = f"{bathing}.csv"
                final_path = os.path.join(download_dir, filename)
                print("Saving data")
                await download.save_as(final_path)
                return final_path
            finally:
                await page.close()
        finally:
            try:
                if context is not None:
                    await context.close()
            finally:
                await browser.close()


# ---------------------------------------------------------
# PARSE CSV → JSON RECORDS
# ---------------------------------------------------------
def parse_csv_to_records(csv_path):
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
    is_lambda = bool(os.getenv("AWS_LAMBDA_FUNCTION_NAME"))
    use_days = 3 if "runner" in pathcontains or is_lambda else 5
    print(f"Delta days = {use_days}")

    end_date = date.today()
    start_date = end_date - timedelta(days=use_days)
    print(f"Start date: {start_date}")

    start_str = start_date.strftime("%Y-%m-%d")
    end_str = end_date.strftime("%Y-%m-%d")
    print(f"End date: {end_str}")

    downloaded_files = []
    all_records = []

    site = "SANDGATE GRANVILLE PARADE"

    url = (
        f"https://riversandseaswatch.southernwater.co.uk/release-history?"
        f"BathingSite={site}&StartDate={start_str}T00%3A00&EndDate={end_str}T23%3A59"
    )

    try:
        csv_path = await get_sewage(url, download_dir)
        if csv_path:
            downloaded_files.append(csv_path)
            records = parse_csv_to_records(csv_path)
            all_records.extend(records)
    except Exception as e:
        logging.exception("Failed to collect sewage data for %s", site)
        raise RuntimeError(
            f"Failed to collect sewage data for {site}: {type(e).__name__}: {e}"
        ) from e

    if not os.path.exists(report_dir):
        os.makedirs(report_dir)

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
