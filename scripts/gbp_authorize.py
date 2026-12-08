"""Google ビジネスプロフィールへの接続を1回だけ許可する（PC で実行）。

    python scripts/gbp_authorize.py

ブラウザが開くので、お店のプロフィールを管理している Google アカウントで「許可」を押す。
結果（リフレッシュトークン）は secrets/gbp_token.json に保存し、画面には表示しない。
最後に、そのアカウントで見えるお店の一覧（アカウント名・店名・ID）だけを表示する。
"""
import json
from pathlib import Path

import requests
from google.auth.transport.requests import Request
from google_auth_oauthlib.flow import InstalledAppFlow

BASE = Path(__file__).resolve().parent.parent
CLIENT = BASE / "secrets" / "gbp_oauth_client.json"
TOKEN = BASE / "secrets" / "gbp_token.json"
SCOPES = ["https://www.googleapis.com/auth/business.manage"]


def main():
    flow = InstalledAppFlow.from_client_secrets_file(str(CLIENT), SCOPES)
    creds = flow.run_local_server(port=8799, prompt="consent", access_type="offline", open_browser=False)
    if not creds.refresh_token:
        raise SystemExit("リフレッシュトークンが取れませんでした。もう一度やり直してください。")
    TOKEN.write_text(creds.to_json(), encoding="utf-8")
    print("許可の結果を secrets/gbp_token.json に保存しました。")

    creds.refresh(Request())
    headers = {"Authorization": f"Bearer {creds.token}"}
    r = requests.get("https://mybusinessaccountmanagement.googleapis.com/v1/accounts", headers=headers, timeout=20)
    if r.status_code != 200:
        print("アカウント一覧の取得に失敗:", r.status_code, r.text[:300])
        return
    for acc in r.json().get("accounts", []):
        print(f"アカウント: {acc.get('accountName')} ({acc.get('name')}, 種類 {acc.get('type')}, 役割 {acc.get('role')})")
        lr = requests.get(
            f"https://mybusinessbusinessinformation.googleapis.com/v1/{acc['name']}/locations",
            headers=headers,
            params={"readMask": "name,title,storefrontAddress,specialHours", "pageSize": 100},
            timeout=20,
        )
        if lr.status_code != 200:
            print("  お店一覧の取得に失敗:", lr.status_code, lr.text[:300])
            continue
        for loc in lr.json().get("locations", []):
            addr = loc.get("storefrontAddress", {})
            n_special = len(loc.get("specialHours", {}).get("specialHourPeriods", []))
            print(f"  お店: {loc.get('title')} | {loc.get('name')} | {''.join(addr.get('addressLines', []))} | 特別営業時間 {n_special} 件")


if __name__ == "__main__":
    main()
