# WSL 藍牙啟動與掛載

目前使用的藍牙介面：

- 裝置：`Intel(R) Wireless Bluetooth(R)`
- VID:PID：`8087:0026`
- 目前 BUSID：`2-14`（重新插拔或重新枚舉後可能改變）

## 一次性設定

以下設定已完成，通常不需要在每次開機時重做。

### 1. Windows 安裝 usbipd-win

在 Windows PowerShell 執行：

```powershell
winget install --interactive --exact dorssel.usbipd-win
```

### 2. Windows 分享藍牙 USB 裝置

以系統管理員身分開啟 Windows PowerShell：

```powershell
usbipd list
usbipd bind --busid 2-14
```

`bind` 的分享設定會保留；如果 BUSID 改變，請先用 `usbipd list` 找出
`Intel(R) Wireless Bluetooth(R)` 的新 BUSID。

### 3. WSL 安裝並啟用 BlueZ

```bash
sudo apt update
sudo apt install -y bluez usbutils
sudo systemctl enable --now bluetooth
```

## 每次 Windows 開機後

1. 先開啟 Ubuntu WSL，讓 WSL 2 虛擬機保持執行。
2. 在 Windows PowerShell 查看目前裝置狀態：

   ```powershell
   usbipd list
   ```

3. 找到 `Intel(R) Wireless Bluetooth(R)`，使用清單內的 BUSID 掛載：

   ```powershell
   usbipd attach --wsl --busid 2-14
   ```

4. 在 WSL 驗證 USB、BlueZ 服務與藍牙控制器：

   ```bash
   lsusb | grep '8087:0026'
   systemctl is-active bluetooth
   bluetoothctl show
   ```

   預期結果為 BlueZ 顯示 `active`，且 `bluetoothctl show` 內包含
   `Powered: yes`。

5. 啟動接收程式：

   ```bash
   cd ~/proj/EMG_receiver
   source .venv/bin/activate
   python exg_program/realtime_exg_acc_custom.py
   ```

## 直接從 WSL 執行 usbipd

WSL 可以透過 Windows interop 呼叫 `usbipd.exe`：

```bash
usbipd.exe list
usbipd.exe attach --wsl --busid 2-14
usbipd.exe detach --busid 2-14
```

若 WSL 尚未載入 Windows 安裝後的新 PATH，使用完整路徑：

```bash
"/mnt/c/Program Files/usbipd-win/usbipd.exe" list
"/mnt/c/Program Files/usbipd-win/usbipd.exe" attach --wsl --busid 2-14
```

## 取消掛載

藍牙掛載到 WSL 期間，Windows 無法使用該藍牙介面。要歸還給 Windows：

```powershell
usbipd detach --busid 2-14
```

若要立即重新掛載，請等待 Windows 完成重新枚舉，再查看一次 BUSID：

```bash
usbipd.exe detach --busid 2-14
sleep 3
usbipd.exe list
usbipd.exe attach --wsl --busid 2-14
```

## 常見訊息

- `already attached to a client`：裝置已掛載，不需要再次執行 `attach`。
- `There is no device with busid`：裝置正在重新枚舉或 BUSID 已改變；等待數秒後執行
  `usbipd list`，再使用清單中的 BUSID。
- `org.bluez was not provided`：BlueZ 沒有執行；在 WSL 執行
  `sudo systemctl restart bluetooth`。
