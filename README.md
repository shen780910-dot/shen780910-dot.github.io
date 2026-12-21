# Steam 願望清單每日更新

在這個資料夾執行 `python3 update.py`，成功後用瀏覽器開啟 `out/index.html`。程式使用 Python 標準函式庫，預設抓取 SteamID `76561198043403621` 的公開願望清單。若抓取失敗，會以非零狀態結束並保留上一版網頁。

- 本機更換帳號時，執行 `STEAMID=你的SteamID64 python3 update.py`。排程則透過目標 repo 的 Actions 變數 `STEAMID` 設定。

如要啟用自動推薦，請在目標 repo 的 GitHub Actions Secrets 新增 `STEAM_API_KEY`，並將對應 Steam 個人檔案的「遊戲詳細資料」設為公開，同時確認總遊戲時數可公開查看。本機執行時可透過同名環境變數提供金鑰。程式用至少玩過 1 小時的遊戲建立興趣檔案，依遊玩時數的對數和標籤順序加權，再根據願望清單遊戲的標籤吻合度與好評率選出首選和推薦。

`recommend.json` 可用來手動加分，依遊戲名稱的子字串比對，不分大小寫。`top` 可直接升為首選，`second` 可升為至少推薦。已擁有的遊戲（依 API 回傳資料判定）與成人內容不列入推薦。缺少金鑰或無法建立興趣檔案時，會退回手動名單。

`exclude` 預設為空陣列，以相同方式比對名稱。命中的遊戲會從推薦與興趣檔案中排除，仍可留在願望清單頁面。

遊玩模式依 Steam 商店的玩家分類判定。支援單人與合作的遊戲會同時進入兩個推薦池，各自排名。手動名單的保底推薦顯示在「全部」模式。PvP 遊戲會從推薦與興趣檔案中排除，可取消勾選「隱藏 PvP 遊戲」來查看。多人、單人、合作、PvP、PvE 等模式標籤不計入興趣或相符分數，原有的標籤位置權重仍保留。

部署時，把 `update.py`、`template.html`、`recommend.json` 放在目標 repo 根目錄，並把 `update.yml` 放在該 repo 的 `.github/workflows/`。Workflow 在台灣時間每天 09:00 排程執行，也可從 Actions 手動啟動。產出的 GitHub Pages 檔案為 `steam-wishlist/index.html`，第一次執行會建立此路徑。
