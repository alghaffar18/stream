// Konfigurasi PM2 untuk Streambos.
// Jalankan:  pm2 start ecosystem.config.js  &&  pm2 save
// PM2 memberi lapisan "anti-stop" tambahan: bila proses mati, otomatis dihidupkan.
//
// Dua proses:
//  - streambos        : aplikasi utama (port 8000) — OPSIONAL; deploy.sh baru
//                       hanya menjalankan panel (semua stream lewat instance).
//  - streambos-panel  : panel multi-instance (port 9000) — membuat instance
//                       baru per subdomain lewat UI web, tanpa terminal.
// Instance yang dibuat panel TIDAK tertulis di file ini — tiap instance punya
// file ecosystem sendiri di panel_data/ecosystem/ (dikelola oleh panel).
module.exports = {
  apps: [
    {
      name: 'streambos',
      // Jalankan uvicorn dari virtualenv secara langsung.
      script: '.venv/bin/uvicorn',
      args: 'app.main:app --host 0.0.0.0 --port 8000',
      interpreter: 'none',
      cwd: __dirname,
      autorestart: true,
      max_restarts: 100,
      restart_delay: 3000,
      min_uptime: 5000,
      kill_timeout: 12000,
      watch: false,
      env: {
        PYTHONUNBUFFERED: '1',
        STREAMBOS_DATA_DIR: __dirname + '/data',
      },
    },
    {
      name: 'streambos-panel',
      script: '.venv/bin/uvicorn',
      args: 'panel.main:app --host 0.0.0.0 --port 9000',
      interpreter: 'none',
      cwd: __dirname,
      autorestart: true,
      max_restarts: 100,
      restart_delay: 3000,
      min_uptime: 5000,
      kill_timeout: 12000,
      watch: false,
      env: {
        PYTHONUNBUFFERED: '1',
      },
    },
  ],
};
