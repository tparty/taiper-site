# 所有リポジトリからのサイト公開

公開先: https://taiper.org、Worker `taiper-site`。`.github/site-release.json` が責務・version・domain・build root・出力を束縛する正本。中央管理repoのcheckoutやcredentialは不要。

## 通常の本番配備

1. PRをmainへマージし、同一コミットの必須CIがすべて成功することを確認する。
2. `Release site from successful main CI` が成果物を無資格で準備し、本番Environmentで承認を待つ。同じコミットの重複実行は二重に承認しない。
3. 承認後、同じ成果物を既存Workerへ配備し、公開されたファイル・ルートとDNS・ドメインの不変を確認する。

- リポジトリ変数 `SITE_DEPLOY_ENABLED=true` と `SITE_AUTO_MAIN_DEPLOY_ENABLED=true` が必要。
- `main` はPRと必須チェック `repository-policy`・`site-source` を要求し、ルールセットでバイパスを許可しない。
- `site-production-taiper` でブランチ `main` を明示的に許可し、既存タグ許可と必須レビューを維持する。
- 本番Environmentに、`taiper-site` だけの Individual Workers Editor を付与した `CLOUDFLARE_WORKER_DEPLOY_TOKEN` と、`taiper.org` の Zone/DNS Read および Workers Metadata Read-Only を付与した `CLOUDFLARE_OBSERVE_TOKEN` を別々に保存する。配備ジョブはCloudflare APIの照合を読み取り用で実行し、Wranglerに渡すCloudflareトークンはWorker専用の配備用だけ。通常経路から旧トークンへの自動切り替えはしない。
- 配備結果が不明なときは配備履歴と受入記録を確認する。再実行で再配備しない。

## タグによる例外公開

通常のmain配備とは別経路。別途承認された例外公開では、契約と同じ版のタグ `site/taiper/v<version>` の初回pushのみを使い、既存Environmentの必須レビューを維持する。この経路のみ既存の `CLOUDFLARE_DEPLOY_TOKEN` を使用する。既存のロールバック記録からの復旧は別操作とする。

成果物と受入記録は90日保存する。長期保存は正式な保管先を使う。
