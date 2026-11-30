"""
介護LP（unou.design/kaigo/）のデイリーレポートを GA4 から作って Slack に投稿する。
GitHub Actions（.github/workflows/daily-report.yml）から毎朝実行される。

必要な環境変数（GitHub Secrets から渡す）
  GA4_PROPERTY_ID   … GA4 のプロパティID（数字だけ。測定ID G-xxxx とは別物）
  GA4_SA_KEY        … GA4 を閲覧できるサービスアカウントの JSON キー（中身そのまま）
  SLACK_WEBHOOK_URL … 投稿先チャンネルの Incoming Webhook URL

任意
  REPORT_PATH       … 集計するページのパス（既定：/kaigo/）
  LAUNCH_DATE       … 累計の起点日（既定：2026-11-13）
  DRY_RUN=1         … Slack に送らず、本文を表示するだけ
"""
import json
import os
import sys
import datetime as dt
from zoneinfo import ZoneInfo

import requests
from google.oauth2 import service_account
from google.auth.transport.requests import Request

JST = ZoneInfo("Asia/Tokyo")
PATH = os.environ.get("REPORT_PATH", "/kaigo/")
LAUNCH = os.environ.get("LAUNCH_DATE", "2026-11-13")
LABELS = {"a": "文面A（/kaigo/a）", "b": "文面B（/kaigo/b）"}
OTHER = "その他（直接・検索など）"


def token():
    info = json.loads(os.environ["GA4_SA_KEY"])
    cred = service_account.Credentials.from_service_account_info(
        info, scopes=["https://www.googleapis.com/auth/analytics.readonly"]
    )
    cred.refresh(Request())
    return cred.token


def run_report(tok, body):
    pid = os.environ["GA4_PROPERTY_ID"].strip()
    r = requests.post(
        f"https://analyticsdata.googleapis.com/v1beta/properties/{pid}:runReport",
        headers={"Authorization": f"Bearer {tok}"},
        json=body,
        timeout=60,
    )
    if r.status_code != 200:
        sys.exit(f"GA4 API error {r.status_code}: {r.text[:500]}")
    return r.json()


def path_filter():
    return {"filter": {"fieldName": "pagePath", "stringFilter": {"matchType": "BEGINS_WITH", "value": PATH}}}


def views_by_content(tok, start, end):
    """閲覧数・ユーザー数を、DM文面（utm_content）別に返す"""
    res = run_report(tok, {
        "dateRanges": [{"startDate": start, "endDate": end}],
        "dimensions": [{"name": "sessionManualAdContent"}],
        "metrics": [{"name": "screenPageViews"}, {"name": "activeUsers"}],
        "dimensionFilter": path_filter(),
        "metricAggregations": ["TOTAL"],
    })
    rows = {}
    for row in res.get("rows", []):
        key = row["dimensionValues"][0]["value"]
        label = LABELS.get(key, OTHER)
        pv = int(row["metricValues"][0]["value"])
        rows[label] = rows.get(label, 0) + pv
    totals = res.get("totals", [{}])[0].get("metricValues", [{"value": "0"}, {"value": "0"}])
    return int(totals[0]["value"]), int(totals[1]["value"]), rows


def leads(tok, start, end):
    """無料相談フォームの送信数（generate_lead イベント）"""
    res = run_report(tok, {
        "dateRanges": [{"startDate": start, "endDate": end}],
        "metrics": [{"name": "eventCount"}],
        "dimensionFilter": {"andGroup": {"expressions": [
            path_filter(),
            {"filter": {"fieldName": "eventName", "stringFilter": {"matchType": "EXACT", "value": "generate_lead"}}},
        ]}},
    })
    rows = res.get("rows", [])
    return int(rows[0]["metricValues"][0]["value"]) if rows else 0


def daily_views(tok, start, end):
    res = run_report(tok, {
        "dateRanges": [{"startDate": start, "endDate": end}],
        "dimensions": [{"name": "date"}],
        "metrics": [{"name": "screenPageViews"}],
        "dimensionFilter": path_filter(),
        "orderBys": [{"dimension": {"dimensionName": "date"}}],
    })
    got = {r["dimensionValues"][0]["value"]: int(r["metricValues"][0]["value"]) for r in res.get("rows", [])}
    out, d = [], dt.date.fromisoformat(start)
    while d <= dt.date.fromisoformat(end):
        out.append((d, got.get(d.strftime("%Y%m%d"), 0)))
        d += dt.timedelta(days=1)
    return out


def md(d):
    return f"{d.month}/{d.day}"


def build_message(y, pv, users, by, lead_y, pv_all, users_all, by_all, lead_all, week):
    order = list(LABELS.values()) + [OTHER]
    lines = [
        f"📊 介護LP デイリーレポート（{md(y)}）",
        f"https://unou.design{PATH}",
        "",
        "■ 昨日",
        f"閲覧数：{pv}（ユーザー {users}人）",
    ]
    lines += [f"・{k}：{by.get(k, 0)}" for k in order]
    lines += [
        f"無料相談の送信：{lead_y}件",
        "",
        f"■ 公開（{md(dt.date.fromisoformat(LAUNCH))}）からの累計",
        f"閲覧数：{pv_all}（ユーザー {users_all}人）",
    ]
    lines += [f"・{k}：{by_all.get(k, 0)}" for k in order]
    lines += [
        f"無料相談の送信：{lead_all}件",
        "",
        "■ 直近7日の閲覧数",
        " / ".join(f"{md(d)} {v}" for d, v in week),
        "",
        "※ GA4の集計は数時間遅れることがあります。申し込みの詳細はNotion「介護LP_お問い合わせ」で確認できます。",
    ]
    return "\n".join(lines)


def main():
    today = dt.datetime.now(JST).date()
    y = today - dt.timedelta(days=1)
    ys = y.isoformat()
    tok = token()
    pv, users, by = views_by_content(tok, ys, ys)
    pv_all, users_all, by_all = views_by_content(tok, LAUNCH, ys)
    lead_y = leads(tok, ys, ys)
    lead_all = leads(tok, LAUNCH, ys)
    week = daily_views(tok, (y - dt.timedelta(days=6)).isoformat(), ys)
    text = build_message(y, pv, users, by, lead_y, pv_all, users_all, by_all, lead_all, week)
    print(text)
    if os.environ.get("DRY_RUN") == "1":
        return
    r = requests.post(os.environ["SLACK_WEBHOOK_URL"], json={"text": text}, timeout=30)
    if r.status_code != 200:
        sys.exit(f"Slack error {r.status_code}: {r.text[:300]}")


if __name__ == "__main__":
    main()
