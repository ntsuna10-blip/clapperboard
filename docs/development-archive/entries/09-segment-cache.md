# 內容定址的正規化片段快取

| 項目 | 內容 |
| --- | --- |
| 分類 | 實測（tested） |
| 狀態 | 選用；`reuse_segments` 預設關閉，CLI 以 `--reuse-segments` 開啟 |
| 驗證日期 | 2026-11-21 |
| 授權 | 本 repository 原創程式碼，GPL-3.0-only；依賴外部 FFmpeg 執行檔，未散布其內容。 |

## 問題

同一批已驗收片段在重剪、重跑或補拍比較時會被重新編碼，浪費時間與磁碟。直接用檔名或時間戳記重用，又可能拿到舊規格或損壞的輸出，讓交付版本與收據對不上。

## 原則

快取鍵要涵蓋真正影響輸出的輸入：來源 sha、片段 sha、交付規格（寬、高、fps）與編碼器版本。鍵相同才可能重用；命中後仍要驗證檔案，失敗就重新編碼該片段。重用與否寫進組裝結果，讓收據看得出哪些片段是重用、哪些是重編。

## 試過與失敗

以檔名或時間戳記當快取鍵，會在轉檔參數變更後拿到不相容的片段。改為對 binding 做 `json_sha256`、以雜湊值當目錄名稱之後，規格或編碼器變更自然失效。另一次測試刻意汙染快取檔，確認只有壞掉的那一個片段會重編，其他仍重用。

## 決策

- 快取目錄為 `story-normalized-segments-v1`，每筆 binding 以雜湊值命名。
- binding 包含來源 sha、片段 sha、交付寬高與 fps、編碼器 sha（組裝與正規化程式、ffmpeg 與其 DLL 的雜湊）。
- 重用前驗證目標檔；失敗只重編該片段，不整批作廢。
- `assemble` 的 `reuse_segments` 預設為 `False`，由呼叫端或 CLI 明確開啟，避免未驗證路徑自動生效。
- 結果記錄 `segment_reuse` 與每段的 `action`，供收據核對。

## 目前狀態

選用。功能已進 `production/segment_cache.py` 並被整片組裝使用；程式與測試都在預設產線中，但快取重用預設關閉，需要明確開啟。

## 授權與來源

本 repository 原創程式碼，GPL-3.0-only。快取內容由使用者自己的素材與 FFmpeg 產生，不在 repository 散布；FFmpeg 依其自身授權取得與使用。

## 證據

- `production/segment_cache.py:17` 定義快取目錄，`production/segment_cache.py:38` 產生 binding，`production/segment_cache.py:43` 重用，`production/segment_cache.py:60` 儲存。
- `production/assemble_story_cut.py:262` 是組裝參數（`reuse_segments` 預設關閉），`production/assemble_story_cut.py:313` 建立快取。
- `tests/test_story_cut_assembly.py:221` 驗證冷啟動全編碼、暖啟動全重用，`tests/test_story_cut_assembly.py:235` 驗證損壞片段只重編該段。
- commits `d6eed55`（2026-11-21）與 `e8db1ca`（2026-11-21）。

## 相關

- [產物版本、鎖定與寫入圍籬](04-artifact-write-fence.md)
- [無 Studio 的排程製片鏈](06-scheduled-production.md)
- [影片管線](../../../development/FILM_PIPELINE.md)
- [開發紀錄索引](../README.md)

## English summary

Normalised segments are cached under a content key that covers the source hash, clip hash, delivery geometry and encoder identity, so a change in any of them invalidates the entry. A hit is revalidated before reuse; a corrupted file causes only that segment to be re-encoded. Reuse is opt-in and the assembly result records which segments were reused and which were encoded.

