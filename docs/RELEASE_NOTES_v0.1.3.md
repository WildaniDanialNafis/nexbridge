# NexBridge v0.1.3 — Full LAN Runtime

## Ringkasan

Arsip penuh yang dapat dipasang bersih tanpa menyalin konfigurasi dari versi sebelumnya.

## Perubahan

- `npm run setup:lan` membuat token acak terpisah dan file konfigurasi lokal secara otomatis.
- `npm run start:lan` menjadi satu pintu masuk untuk Worker, Python Agent, dan Next.js.
- Launcher menunggu Worker siap, menunggu Agent benar-benar terkoneksi, lalu menjalankan Next.js.
- Launcher mendeteksi IP LAN, menyetel `allowedDevOrigins`, menampilkan URL HP, dan mengawasi service agar tidak berhenti diam-diam.
- QA Python memakai `agent/.venv`, sehingga tidak bergantung pada interpreter sistem.
- Dashboard memberikan timeout diagnostik jika Agent online tetapi respons daftar folder tidak diterima.
- Scope tetap terbatas pada `list_folders` dan `create_folder` di `~/Downloads`.

## Batasan

- Pengujian end-to-end fisik dari HP perlu dilakukan pada jaringan pengguna.
- LAN menggunakan HTTP/WS tanpa TLS.
- Dashboard token berada di browser pada prototype ini; jangan deploy ke internet publik.
