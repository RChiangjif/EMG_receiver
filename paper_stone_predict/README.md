# CH1 即時手勢狀態辨識

這個資料夾使用 EXG 板的 **CH1** 判斷目前手勢是 `paper`（張手）或
`stone`（握拳）。CH2、CH3、CH4 完全不會用於訓練、推論或 EMG 顯示；ACC 只沿用
舊版程式曾顯示三軸 ACC，但 ACC 不會送入模型。新版即時推論已整合為
localhost 網站的 `emg_hand_state` 外掛，這個資料夾保留離線訓練工具。

模型是 NumPy 實作的小型神經網路：1 秒（250 點）的 CH1 視窗先轉成時域與頻域
特徵，再經過 `13 -> 32 -> 16 -> 2` 的兩層 ReLU MLP。即時程式每 0.2 秒推論一次，
並以最近三次結果及遲滯門檻穩定輸出。

## 安裝、訓練與啟動

建議沿用上一層專案的虛擬環境：

```bash
cd ~/proj/EMG_receiver
source .venv/bin/activate
pip install -r paper_stone_predict/requirements.txt

cd paper_stone_predict
python train_model.py
python realtime_hand_status.py
```

`train_model.py` 預設讀取所有 `data/paper*.csv` 與 `data/stone*.csv`，輸出
`model/hand_state_model.npz`。目前第二段 paper 資料是
`paper_session05_trimmed.csv`，已移除原始錄音最後 10 秒。畫面連上
`EXG_34DA4082` 後會自動開始接收及推論，不需要按 Start；累積第一秒 CH1 後顯示
第一個結果。

畫面包含：

- 最新 CH1 波形由 localhost 儀表板的 10 秒 buffer 與顯示濾波提供
- 最新 5 秒三軸 ACC
- 最新 5 秒 `PAPER`（藍）／`STONE`（橘）時間線
- 目前狀態及平滑後信心值

若裝置名稱不同：

```bash
python realtime_hand_status.py --device-name YOUR_DEVICE_NAME
```

加入新的錄音後，可指定多個 session 一起重訓：

```bash
python train_model.py \
  --paper data/paper.csv data/paper_session02.csv \
  --stone data/stone.csv data/stone_session02.csv
```

訓練／驗證以完整 5 秒時間區塊切分，跨區塊的重疊視窗會丟棄，避免相鄰樣本同時
出現在兩側。目前原始資料每一類只有一段錄音，因此終端顯示的 validation accuracy
只能確認程式與該次錄音可分，不能代表換一天、重貼電極或換使用者後的準確率；實際使用
前應補錄多個 session，並保留整個 session 作最終測試。
