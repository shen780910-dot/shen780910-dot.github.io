import json
import os
import re
import sys
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from http.client import HTTPException
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import urlopen


ROOT = Path(__file__).resolve().parent
API = "https://api.steampowered.com"
DEFAULT_STEAMID = "76561198043403621"
BATCH_SIZE = 100
TAIPEI = timezone(timedelta(hours=8))


class UpdateError(Exception):
    pass


def fetch_list(path, params, field, label):
    url = f"{API}/{path}?{urlencode(params)}"
    for attempt in range(4):
        try:
            with urlopen(url, timeout=30) as response:
                payload = json.load(response)
            data = payload.get("response") if isinstance(payload, dict) else None
            records = data.get(field) if isinstance(data, dict) else None
            if not isinstance(records, list):
                raise UpdateError(f"回應格式不正確，預期 response.{field} 為陣列")
            return records
        except HTTPError as exc:
            reason = f"HTTP {exc.code}"
        except URLError as exc:
            reason = f"連線失敗（{type(exc.reason).__name__}）"
        except (UnicodeError, json.JSONDecodeError):
            reason = "回應不是有效的 JSON"
        except (HTTPException, OSError) as exc:
            reason = f"讀取失敗（{type(exc).__name__}）"
        except UpdateError as exc:
            reason = str(exc)

        if attempt < 3:
            delay = attempt + 1
            print(f"{label}：{reason}，{delay} 秒後重試。", file=sys.stderr)
            time.sleep(delay)
    raise UpdateError(f"{label}：{reason}（已重試 3 次）")


def wishlist_appids():
    steamid = os.environ.get("STEAMID", DEFAULT_STEAMID)
    if not (steamid.isascii() and steamid.isdecimal()):
        raise UpdateError("STEAMID 必須是數字格式的 SteamID64")
    items = fetch_list(
        "IWishlistService/GetWishlist/v1/", {"steamid": steamid}, "items", "願望清單 API"
    )
    if not items:
        raise UpdateError("願望清單為空，沒有可更新的遊戲")
    appids = []
    for item in items:
        appid = item.get("appid") if isinstance(item, dict) else None
        if type(appid) is not int or appid <= 0:
            raise UpdateError("願望清單回應格式不正確，遊戲項目缺少有效的 appid")
        appids.append(appid)
    return list(dict.fromkeys(appids))


def store_items(appids):
    for start in range(0, len(appids), BATCH_SIZE):
        request = {
            "ids": [{"appid": appid} for appid in appids[start:start + BATCH_SIZE]],
            "context": {"country_code": "TW", "language": "tchinese"},
            "data_request": {
                "include_basic_info": True,
                "include_reviews": True,
                "include_tag_count": 8,
                "include_release": True,
                "include_assets": True,
            },
        }
        yield from fetch_list(
            "IStoreBrowseService/GetItems/v1",
            {"input_json": json.dumps(request, separators=(",", ":"))},
            "store_items",
            "遊戲詳細資料 API",
        )


def tag_names():
    tags = fetch_list(
        "IStoreService/GetTagList/v1/", {"language": "tchinese"}, "tags", "標籤 API"
    )
    if not tags:
        raise UpdateError("標籤 API 回傳空清單")
    return {tag["tagid"]: tag["name"] for tag in tags}


def collect_rows(appids, names, recommendations):
    top = [keyword.casefold() for keyword in recommendations["top"]]
    second = [keyword.casefold() for keyword in recommendations["second"]]
    rows = []
    counts = Counter()
    for item in store_items(appids):
        if item.get("success", 1) != 1 and not item.get("name"):
            continue

        price = item.get("best_purchase_option") or {}
        reviews = (item.get("reviews") or {}).get("summary_filtered") or {}
        basic = item.get("basic_info") or {}
        release_date = (item.get("release") or {}).get("steam_release_date")
        tags = [names[tagid] for tagid in (item.get("tagids") or [])[:8] if tagid in names]
        counts.update(tags[:5])

        name = item["name"]
        folded = name.casefold()
        rec = 0
        if any(keyword in folded for keyword in top):
            rec = 2
        elif any(keyword in folded for keyword in second):
            rec = 1

        final_price = price.get("final_price_in_cents") or 0
        rows.append({
            "id": item["appid"],
            "n": name,
            "pct": price.get("discount_pct") or 0,
            "p": float(final_price) / 100,
            "o": float(price.get("original_price_in_cents") or final_price) / 100,
            "rv": reviews.get("percent_positive") or 0,
            "rc": reviews.get("review_count") or 0,
            "tags": tags,
            "y": time.gmtime(release_date).tm_year if release_date else 0,
            "adult": bool({3, 4}.intersection(item.get("content_descriptorids") or [])),
            "rec": rec,
            "desc": (basic.get("short_description") or "")[:120],
            "free": bool(price.get("is_free") or item.get("is_free")),
        })
    if not rows:
        raise UpdateError("遊戲詳細資料 API 回傳 0 筆可用資料")
    return rows, [tag for tag, _ in counts.most_common(24)]


def write_page(rows, tags):
    output = ROOT / "out" / "index.html"
    template = (ROOT / "template.html").read_text(encoding="utf-8")
    replacements = {
        "__DATA__": json.dumps(rows, ensure_ascii=False).replace("<", r"\u003c"),
        "__TAGS__": json.dumps(tags, ensure_ascii=False).replace("<", r"\u003c"),
        "__UPDATED__": datetime.now(TAIPEI).strftime("%Y-%m-%d %H:%M"),
    }
    html = re.sub(r"__DATA__|__TAGS__|__UPDATED__", lambda match: replacements[match[0]], template)
    output.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(
        dir=output.parent, encoding="utf-8", mode="w", delete=False
    ) as temp:
        temp_path = Path(temp.name)
        try:
            temp.write(html)
            temp.close()
            temp_path.replace(output)
        finally:
            temp_path.unlink(missing_ok=True)


def main():
    try:
        recommendations = json.loads((ROOT / "recommend.json").read_text(encoding="utf-8"))
        appids = wishlist_appids()
        rows, tags = collect_rows(appids, tag_names(), recommendations)
        write_page(rows, tags)
    except UpdateError as exc:
        print(f"更新失敗：{exc}", file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError) as exc:
        print(f"更新失敗：無法讀取、處理或輸出資料（{type(exc).__name__}）", file=sys.stderr)
        return 1

    sales = sum(row["pct"] > 0 for row in rows)
    recommended = sum(row["rec"] > 0 for row in rows)
    print(f"已產出 out/index.html，共 {len(rows)} 筆，特價 {sales} 筆，推薦 {recommended} 筆。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
