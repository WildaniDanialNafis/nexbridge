# Panduan Memulai NexBridge v0.3.4 di Ubuntu

## 1. Prasyarat

- Ubuntu dengan terminal.
- Node.js 20.9 atau lebih baru dan npm.
- Python 3.11 atau lebih baru.
- Git, `python3-venv`, `python3-pip`, `curl`, `iproute2`, dan `openssl`.
- HP dan laptop berada pada Wi-Fi yang sama untuk pengujian LAN.

Pasang komponen Ubuntu yang diperlukan:

```bash
sudo apt update
sudo apt install -y git python3 python3-venv python3-pip curl iproute2 openssl
```

Periksa versi:

```bash
node --version
npm --version
python3 --version
git --version
```

## 2. Ekstrak full archive

Letakkan `nexbridge-v0.3.4-full.tar.xz` di `~/Downloads`, lalu jalankan:

```bash
cd ~/Downloads
mkdir -p ~/nexbridge-backups
if [ -d nexbridge ]; then
  mv nexbridge ~/nexbridge-backups/nexbridge-v0.3.3-$(date +%Y%m%d-%H%M%S)
fi
tar -xJf nexbridge-v0.3.4-full.tar.xz
cd ~/Downloads/nexbridge
```

Jangan hapus backup sampai versi baru lolos pengujian manual.

## 3. Install dan setup

```bash
npm install
```

Tunggu sampai selesai dan prompt terminal kembali. Jangan menekan `Ctrl+C` saat proses berjalan. Jika npm menampilkan install scripts yang belum disetujui, periksa nama paketnya. Untuk dependency tooling yang memang digunakan proyek:

```bash
npm install-scripts ls
npm install-scripts approve esbuild
npm install-scripts approve workerd
```

Setelah instalasi selesai, buat token/config lokal:

```bash
npm run setup:lan
```

Setup membuat token acak dan file konfigurasi owner-only. Jangan commit atau membagikan `.env.local`, `worker/.dev.vars`, atau `agent/.env`.

## 4. QA

```bash
npm run qa:local
```

QA menjalankan dependency preflight, ESLint, Next.js production build/TypeScript, bridge tests, Worker JavaScript/TOML checks, dan Python Agent unit tests. Unit tests Agent tidak perlu mengunduh package WebSocket; Agent runtime tetap memasang dependency tersebut melalui virtual environment saat dijalankan.

## 5. Jalankan semua service

```bash
npm run start:lan
```

Satu launcher menjalankan Cloudflare Worker/Durable Object relay (`8787`), Python Agent, dan Next.js Dashboard (`3001`). Buka URL LAN yang dicetak dari HP di Wi-Fi yang sama. Biarkan terminal launcher tetap berjalan.

### Memilih IP LAN secara manual (opsional)

Launcher sekarang mendahulukan alamat IPv4 interface fisik Wi-Fi/Ethernet dan mengabaikan interface virtual umum seperti Docker, VPN, dan bridge. Jika laptop memiliki beberapa jaringan aktif, semua alamat fisik yang terdeteksi akan dicetak. Pilih alamat yang satu jaringan dengan HP.

Untuk memaksa salah satu alamat yang terdeteksi:

```bash
NEXBRIDGE_LAN_IP_OVERRIDE=192.168.18.248 npm run start:lan
```

Ganti alamat contoh dengan IPv4 Wi-Fi/Ethernet laptop yang benar-benar dapat dijangkau HP. Override hanya diterima bila alamat tersebut terdeteksi aktif pada laptop.

## 6. Project Manager dan Git Manager

- Proyek harus berada langsung di `~/Downloads` dan memiliki `package.json` reguler.
- Dari kartu proyek, pilih Git Manager untuk memeriksa branch, upstream, remote, dan perubahan.
- Fetch/Pull/Push/Stage/Commit/Switch meminta konfirmasi.
- Git memakai SSH agent, credential helper, dan config milik Ubuntu. Siapkan autentikasi di terminal laptop terlebih dahulu.

## 7. Bash Paste Console

Pilih proyek, buka **Command Console**, lalu tempel seluruh blok command ke editor. Contoh:

```bash
cd ~/Downloads/birthday-card && git pull --ff-only
npm install
npm run build && npm run lint
npm run dev
```

Tekan **Run Bash script** atau Ctrl+Enter/Cmd+Enter. NexBridge menampilkan isi script untuk konfirmasi. Setelah disetujui, Agent menjalankan seluruh blok sebagai satu proses Bash dan mengirim stdout/stderr secara realtime. Proses panjang seperti development server tetap berjalan sebagai managed process dan dapat di-Stop atau Restart.

Boleh menggunakan multi-line, `&&`, `||`, `;`, pipe, redirect, `cd`, variable, command substitution, loop, conditional, serta heredoc. Markdown fences dan prompt terminal umum seperti `nafis@laptop:~/Downloads$` akan dibersihkan jika ditempel bersama code block.

**Penting:** ini Bash non-interaktif, bukan terminal PTY penuh. stdin ditutup; prompt password, `sudo` interaktif, `vim`, dan aplikasi TUI belum didukung. Jalankan hanya script yang kamu pahami. Bash memakai hak akses akun Ubuntu dan bukan sandbox; command dapat mengakses file di luar proyek.

## 8. Troubleshooting

- **Project tidak terdeteksi:** folder harus berada langsung di `~/Downloads` dan berisi `package.json` reguler.
- **Git gagal autentikasi:** pastikan SSH agent/credential helper Git berfungsi dari terminal Ubuntu biasa.
- **Bash command gagal:** periksa log dan exit code; pastikan command tersedia di PATH Agent. Perintah yang meminta input interaktif tidak didukung.
- **Proses tidak muncul:** periksa tab Processes dan log pada `.local-logs/`.
- **Dashboard terus Connecting:** gunakan URL IP Wi-Fi/Ethernet yang dicetak launcher, bukan IP Docker/VPN/bridge. Log Worker harus mencatat `WebSocket accepted` untuk `role=agent` dan `role=dashboard`. Jika HP membuka IP LAN kedua, launcher sekarang mengizinkan semua IPv4 fisik aktif melalui `allowedDevOrigins`. Jika perlu, jalankan dengan `NEXBRIDGE_LAN_IP_OVERRIDE=<IP-WIFI> npm run start:lan`. Jika Worker mencatat `authentication rejected`, periksa token konfigurasi lokal.
- **Port bentrok:** periksa `ss -lntp | grep -E ':(3001|8787)\\b'` dan hentikan instance lama.

## 9. Batas keamanan

Rilis ini hanya untuk LAN pribadi tepercaya. Jangan gunakan port forwarding atau public tunnel. Dialog konfirmasi tidak mengisolasi proses. Bash dapat mengakses file dan jaringan sesuai permission user Ubuntu. Akses internet publik membutuhkan autentikasi kuat, TLS, server-side approval, audit, rate limiting, dan sandbox OS.
