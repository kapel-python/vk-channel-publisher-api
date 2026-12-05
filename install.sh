#!/usr/bin/env bash
set -euo pipefail
if [[ ${EUID} -ne 0 ]]; then echo 'Запустите установку от root через sudo.' >&2; exit 1; fi
cd "$(dirname "$0")"
if [[ ! -t 0 ]]; then echo 'Нужен интерактивный терминал.' >&2; exit 1; fi
if [[ -e /opt/autopost || -e /var/www/autopost ]]; then echo 'Каталог autopost уже существует: установка остановлена, чтобы не перезаписать данные.' >&2; exit 1; fi
if ss -ltnH '( sport = :80 )' | grep -q .; then echo 'Порт 80 занят: существующие сервисы не изменены.' >&2; exit 1; fi
for file in /etc/systemd/system/autopost.service /etc/systemd/system/autopost.timer /etc/systemd/system/autopost-web.service /etc/logrotate.d/autopost; do
  if [[ -e "$file" ]]; then echo "Файл $file уже существует, установка остановлена." >&2; exit 1; fi
done
if id autopost &>/dev/null; then echo 'Пользователь autopost уже существует, установка остановлена.' >&2; exit 1; fi
read -r -p 'Публичный URL (например http://IP): ' base
if [[ ! "$base" =~ ^https?://[A-Za-z0-9.:-]+$ ]]; then echo 'Некорректный URL.' >&2; exit 1; fi
if [[ $base == https:* ]]; then echo 'Установщик настраивает только HTTP. HTTPS требует домена и отдельной настройки.' >&2; exit 1; fi
read -r -s -p 'API-ключ GPTunnel (не отображается): ' key; echo
if [[ -z "$key" || "$key" == *$'\n'* || "$key" == *\'* || "$key" == *\"* || "$key" == *\#* || "$key" == *' '* ]]; then echo 'Некорректный ключ.' >&2; exit 1; fi
export DEBIAN_FRONTEND=noninteractive
apt-get update
nginx_was_installed=0
if dpkg-query -W -f='${Status}' nginx 2>/dev/null | grep -q "install ok installed"; then nginx_was_installed=1; fi
apt-get install -y python3 python3-venv nginx logrotate curl fonts-dejavu-core
# Only stop/disable the default unit if this installation just installed it.
if [[ $nginx_was_installed == 0 ]]; then systemctl disable --now nginx.service; fi
# An existing web server may have been started by package installation.
if ss -ltnH '( sport = :80 )' | grep -q .; then echo 'Порт 80 занят после установки nginx. Остановите конфликтующий сервис самостоятельно и повторите установку; чужие сервисы не изменялись.' >&2; exit 1; fi
useradd --system --home-dir /opt/autopost --shell /usr/sbin/nologin autopost
install -d -o autopost -g autopost -m 750 /opt/autopost
install -d -o autopost -g autopost -m 755 /var/www/autopost /var/www/autopost/img /var/www/autopost/p
install -o autopost -g autopost -m 644 autopost.py themes.json requirements.txt /opt/autopost/
install -o autopost -g autopost -m 600 .env.example /opt/autopost/.env
# Values validated above; no command arguments contain the API key.
KEY_VALUE="$key" BASE_VALUE="$base" python3 - <<'PY'
import os,pathlib
p=pathlib.Path('/opt/autopost/.env')
s=p.read_text().replace('GPTUNNEL_API_KEY=','GPTUNNEL_API_KEY='+os.environ['KEY_VALUE']).replace('BASE_URL=http://YOUR_PUBLIC_IP','BASE_URL='+os.environ['BASE_VALUE'])
p.write_text(s); p.chmod(0o600)
PY
unset key
python3 -m venv /opt/autopost/.venv
/opt/autopost/.venv/bin/pip install -r /opt/autopost/requirements.txt
# Browser and OS dependencies are needed only for the optional HTML mode.
install -d -o autopost -g autopost /opt/autopost/browsers /opt/autopost/nginx
PLAYWRIGHT_BROWSERS_PATH=/opt/autopost/browsers /opt/autopost/.venv/bin/playwright install --with-deps chromium
chown -R autopost:autopost /opt/autopost
install -o autopost -g autopost -m 640 /dev/null /var/log/autopost.log
install -m 644 deploy/autopost.service deploy/autopost-web.service deploy/autopost.timer /etc/systemd/system/
install -m 644 deploy/logrotate /etc/logrotate.d/autopost
install -m 755 deploy/set-interval.sh /opt/autopost/set-interval.sh
install -o autopost -g autopost -m 644 deploy/nginx.conf /opt/autopost/nginx.conf
systemctl daemon-reload
systemctl enable --now autopost-web.service
# Never enable or start the paid generation timer automatically.
systemctl disable autopost.timer >/dev/null 2>&1 || true
printf '\nУстановка завершена. Таймер выключен.\nСначала выполните тест согласно README.\nЛента: %s/feed.xml\n' "$base"
