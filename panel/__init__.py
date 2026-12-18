"""Streambos Panel — control panel multi-instance.

Aplikasi kecil terpisah yang berjalan di port sendiri (default 9000) dan
bertugas menyediakan instance Streambos baru per subdomain: membuat folder
data, menyalakan proses PM2 di port unik, dan menulis blok site Caddy agar
HTTPS/SSL terbit otomatis.
"""

__version__ = "1.0.0"
