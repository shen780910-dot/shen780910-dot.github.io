import json
import math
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
TAG_WEIGHTS = (1.0, 0.9, 0.8, 0.7, 0.6, 0.5, 0.4, 0.3)
TAIPEI = timezone(timedelta(hours=8))


class UpdateError(Exception):
    pass


def fetch_list(path, params, field, label, *, empty_if_missing=False, stop_on=()):
    url = f"{API}/{path}?{urlencode(params)}"
    for attempt in range(4):
        try:
            with urlopen(url, timeout=30) as response:
                payload = json.load(response)
            data = payload.get("response") if isinstance(payload, dict) else None
            records = None
            if isinstance(data, dict):
                records = data.get(field, [] if empty_if_missing else None)
            if not isinstance(records, list):
                raise UpdateError(f"回應格式不正確，預期 response.{field} 為陣列")
            return records
        except HTTPError as exc:
            reason = f"HTTP {exc.code}"
            if exc.code in stop_on:
                raise UpdateError(f"{label}：{reason}") from None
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


def wishlist_appids(steamid):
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


def owned_playtimes(steamid):
    key = os.environ.get("STEAM_API_KEY")
    try:
        if not key:
            raise UpdateError("未設定 STEAM_API_KEY")
        games = fetch_list(
            "IPlayerService/GetOwnedGames/v1/",
            {"key": key, "steamid": steamid, "include_played_free_games": 1, "include_appinfo": 0},
            "games",
            "遊玩時數 API",
            empty_if_missing=True,
            stop_on=(401, 403),
        )
        playtimes = {}
        for game in games:
            if not isinstance(game, dict):
                continue
            appid = game.get("appid")
            if type(appid) is int and appid > 0:
                minutes = game.get("playtime_forever")
                playtimes[appid] = minutes if type(minutes) is int and minutes >= 0 else 0
        if not playtimes:
            raise UpdateError("遊玩時數 API 未回傳遊戲，請確認「遊戲詳細資料」已公開")
        return playtimes
    except UpdateError as exc:
        print(f"警告：{exc}，退回手動名單。", file=sys.stderr)
        return {}


def store_items(appids, *, tags_only=False):
    data_request = {"include_tag_count": len(TAG_WEIGHTS)}
    if not tags_only:
        data_request.update(
            include_basic_info=True, include_reviews=True, include_release=True, include_assets=True
        )
    for start in range(0, len(appids), BATCH_SIZE):
        request = {
            "ids": [{"appid": appid} for appid in appids[start:start + BATCH_SIZE]],
            "context": {"country_code": "TW", "language": "tchinese"},
            "data_request": data_request,
        }
        try:
            yield from fetch_list(
                "IStoreBrowseService/GetItems/v1",
                {"input_json": json.dumps(request, separators=(",", ":"))},
                "store_items",
                "遊玩遊戲標籤 API" if tags_only else "遊戲詳細資料 API",
            )
        except UpdateError as exc:
            if not tags_only:
                raise
            print(f"警告：{exc}，略過這批遊玩遊戲。", file=sys.stderr)


def interest_profile(playtimes):
    weights = {appid: math.log1p(minutes / 60) for appid, minutes in playtimes.items() if minutes >= 60}
    scores = Counter()
    included = set()
    for item in store_items(list(weights), tags_only=True):
        if not isinstance(item, dict) or item.get("success", 1) != 1:
            continue
        appid = item.get("appid")
        tagids = item.get("tagids")
        if type(appid) is not int or appid not in weights or appid in included:
            continue
        if not isinstance(tagids, list):
            continue
        contributed = False
        for tagid, position in zip(tagids, TAG_WEIGHTS):
            if type(tagid) is int and tagid > 0:
                scores[tagid] += weights[appid] * position
                contributed = True
        if contributed:
            included.add(appid)
    if not scores:
        return {}, 0
    maximum = max(scores.values())
    return {tagid: score / maximum for tagid, score in scores.items()}, len(included)


def tag_names():
    tags = fetch_list(
        "IStoreService/GetTagList/v1/", {"language": "tchinese"}, "tags", "標籤 API"
    )
    if not tags:
        raise UpdateError("標籤 API 回傳空清單")
    return {tag["tagid"]: tag["name"] for tag in tags}


def collect_rows(appids, names, recommendations, playtimes, interests):
    top = [keyword.casefold() for keyword in recommendations["top"]]
    second = [keyword.casefold() for keyword in recommendations["second"]]
    rows = []
    candidates = []
    counts = Counter()
    for item in store_items(appids):
        if item.get("success", 1) != 1 and not item.get("name"):
            continue

        price = item.get("best_purchase_option") or {}
        reviews = (item.get("reviews") or {}).get("summary_filtered") or {}
        basic = item.get("basic_info") or {}
        release_date = (item.get("release") or {}).get("steam_release_date")
        tagids = (item.get("tagids") or [])[:len(TAG_WEIGHTS)]
        tags = [names[tagid] for tagid in tagids if tagid in names]
        counts.update(tags[:5])

        name = item["name"]
        adult = bool({3, 4}.intersection(item.get("content_descriptorids") or []))
        eligible = item["appid"] not in playtimes and not adult
        rec = 0
        if eligible:
            folded = name.casefold()
            if any(keyword in folded for keyword in top):
                rec = 2
            elif any(keyword in folded for keyword in second):
                rec = 1

        positions = TAG_WEIGHTS[:len(tagids)]
        score = (
            sum(position * interests.get(tagid, 0) for tagid, position in zip(tagids, positions))
            / sum(positions) if positions else 0
        )
        hit_ids = sorted(
            (tagid for tagid in tagids if tagid in names and interests.get(tagid, 0) > 0.3),
            key=interests.__getitem__,
            reverse=True,
        )

        final_price = price.get("final_price_in_cents") or 0
        row = {
            "id": item["appid"],
            "n": name,
            "pct": price.get("discount_pct") or 0,
            "p": float(final_price) / 100,
            "o": float(price.get("original_price_in_cents") or final_price) / 100,
            "rv": reviews.get("percent_positive") or 0,
            "rc": reviews.get("review_count") or 0,
            "tags": tags,
            "y": time.gmtime(release_date).tm_year if release_date else 0,
            "adult": adult,
            "rec": rec,
            "hit": [names[tagid] for tagid in hit_ids[:3]],
            "score": round(score, 2),
            "desc": (basic.get("short_description") or "")[:120],
            "free": bool(price.get("is_free") or item.get("is_free")),
        }
        rows.append(row)
        if eligible and interests:
            candidates.append((score, row))
    if not rows:
        raise UpdateError("遊戲詳細資料 API 回傳 0 筆可用資料")

    candidates.sort(key=lambda entry: (-entry[0], entry[1]["id"]))
    top_count = math.ceil(len(candidates) * 0.10)
    second_count = math.ceil(len(candidates) * 0.25)
    for rank, (_, row) in enumerate(candidates[:second_count], start=1):
        if rank <= top_count and row["rv"] >= 80:
            row["rec"] = 2
        elif row["rv"] >= 75:
            row["rec"] = max(row["rec"], 1)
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
        steamid = os.environ.get("STEAMID", DEFAULT_STEAMID)
        if not (steamid.isascii() and steamid.isdecimal()):
            raise UpdateError("STEAMID 必須是數字格式的 SteamID64")
        appids = wishlist_appids(steamid)
        names = tag_names()
        playtimes = owned_playtimes(steamid)
        interests, included = interest_profile(playtimes)
        if playtimes and not interests:
            print("警告：沒有滿 60 分鐘且有可用標籤的遊戲，退回手動名單。", file=sys.stderr)
        rows, tags = collect_rows(appids, names, recommendations, playtimes, interests)
        write_page(rows, tags)
    except UpdateError as exc:
        print(f"更新失敗：{exc}", file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError) as exc:
        print(f"更新失敗：無法讀取、處理或輸出資料（{type(exc).__name__}）", file=sys.stderr)
        return 1

    hours = sum(playtimes.values()) / 60
    print(f"讀到 {len(playtimes)} 款遊戲（總時數 {hours:.2f} 小時，已納入興趣檔案 {included} 款）。")
    top_tags = Counter(interests).most_common(10)
    tags_summary = "、".join(
        f"{names.get(tagid, f'標籤 {tagid}')} {score:.2f}" for tagid, score in top_tags
    )
    print(f"前 10 個興趣標籤：{tags_summary or '無'}。")
    counts = Counter(row["rec"] for row in rows)
    sales = sum(row["pct"] > 0 for row in rows)
    print(f"已產出 out/index.html，共 {len(rows)} 筆，特價 {sales} 筆，首選 {counts[2]} 款，推薦 {counts[1]} 款。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
