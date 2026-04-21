import json
import os
import asyncio
import sys
import pickle
import base64
import threading
import random
import webbrowser
import subprocess
from datetime import datetime, timedelta
from pathlib import Path
from flask import Flask, render_template_string, jsonify, request
import pystray
from PIL import Image, ImageDraw

from telethon import TelegramClient
from telethon.errors import FloodWaitError
from telethon.tl.functions.messages import GetFullChatRequest
from telethon.tl.functions.channels import GetFullChannelRequest
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

# ============================================================
# БАЗОВЫЕ НАСТРОЙКИ
# ============================================================
CONFIG_FILE = "massenger_data.dat"
LOG_FILE = "massenger.log"
BLACKLIST_FILE = "blacklist.txt"
ANTIBAN_CONFIG_FILE = "antibаn_config.json"
GLOBAL_API_FILE = "global_api.json"
WEB_PORT = 8080
master_password = b"1234"

config = None
accounts_status = {}
is_running = False
loop = asyncio.new_event_loop()
setup_sessions = {}
tray_icon = None
TRAY_TOOLTIP = "Massenger PRO"

# Глобальные API настройки
global_api_settings = {
    "api_id": None,
    "api_hash": None
}

# Анти-бан настройки (упрощённые)
antibаn_settings = {
    "daily_limit": 50,
    "hourly_limit": 10,
    "min_delay": 120,
    "max_delay": 360,
    "night_mode": True,
    "night_start": 1,
    "night_end": 8,
    "start_hour": 9,  # Час начала рассылки
    "start_minute": 0,  # Минута начала рассылки
    "cycle_interval_minutes": 120,  # Интервал между циклами рассылки
}


def normalize_antiban_settings(source):
    defaults = {
        "daily_limit": 50,
        "hourly_limit": 10,
        "min_delay": 120,
        "max_delay": 360,
        "night_mode": True,
        "night_start": 1,
        "night_end": 8,
        "start_hour": 9,
        "start_minute": 0,
        "cycle_interval_minutes": 120,
    }

    if not isinstance(source, dict):
        source = {}

    def as_int(key, min_value, max_value):
        raw = source.get(key, defaults[key])
        try:
            value = int(raw)
        except (TypeError, ValueError):
            value = defaults[key]
        return max(min_value, min(max_value, value))

    normalized = {
        "daily_limit": as_int("daily_limit", 1, 10000),
        "hourly_limit": as_int("hourly_limit", 1, 5000),
        "min_delay": as_int("min_delay", 1, 86400),
        "max_delay": as_int("max_delay", 1, 86400),
        "night_mode": bool(source.get("night_mode", defaults["night_mode"])),
        "night_start": as_int("night_start", 0, 23),
        "night_end": as_int("night_end", 0, 23),
        "start_hour": as_int("start_hour", 0, 23),
        "start_minute": as_int("start_minute", 0, 59),
        "cycle_interval_minutes": as_int("cycle_interval_minutes", 5, 1440),
    }

    if normalized["hourly_limit"] > normalized["daily_limit"]:
        normalized["hourly_limit"] = normalized["daily_limit"]

    if normalized["min_delay"] > normalized["max_delay"]:
        normalized["min_delay"], normalized["max_delay"] = normalized["max_delay"], normalized["min_delay"]

    return normalized


def create_tray_image():
    image = Image.new('RGB', (64, 64), color=(30, 27, 75))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((6, 6, 58, 58), radius=12, fill=(99, 102, 241))
    draw.text((19, 20), "M", fill=(255, 255, 255))
    return image


def start_tray():
    global tray_icon

    def open_ui(_icon=None, _item=None):
        webbrowser.open(f'http://127.0.0.1:{WEB_PORT}')

    def toggle_system(_icon=None, _item=None):
        global is_running
        is_running = not is_running
        write_log(f"[TRAY] {'Запуск' if is_running else 'Пауза'} через трей")

    def quit_app(icon, _item):
        write_log("[TRAY] Завершение приложения")
        icon.stop()
        os._exit(0)

    tray_icon = pystray.Icon(
        "massenger_pro",
        create_tray_image(),
        TRAY_TOOLTIP,
        menu=pystray.Menu(
            pystray.MenuItem("Открыть интерфейс", open_ui, default=True),
            pystray.MenuItem("Старт/Пауза рассылки", toggle_system),
            pystray.MenuItem("Выход", quit_app),
        ),
    )
    tray_icon.run()


def ensure_background_process():
    if "--detached" in sys.argv or os.environ.get("MASSENGER_NO_DETACH") == "1":
        return

    script_path = str(Path(__file__).resolve())
    args = [sys.executable, script_path, "--detached"]
    kwargs = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
    }

    if os.name == "nt":
        kwargs["creationflags"] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True

    subprocess.Popen(args, **kwargs)
    print("✅ Процесс переведён в фоновый режим. Можно закрыть консоль.")
    sys.exit(0)

# ============================================================
# ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ
# ============================================================
def write_log(msg):
    ts = datetime.now().strftime('%H:%M:%S')
    try:
        with open(LOG_FILE, 'a', encoding='utf-8') as f:
            f.write(f"[{ts}] {msg}\n")
    except:
        pass

def get_blacklist_raw():
    if not os.path.exists(BLACKLIST_FILE): 
        return ""
    try:
        for encoding in ['utf-8', 'cp1251', 'latin-1']:
            try:
                with open(BLACKLIST_FILE, 'r', encoding=encoding) as f:
                    content = f.read()
                with open(BLACKLIST_FILE, 'w', encoding='utf-8') as f:
                    f.write(content)
                return content
            except:
                continue
        with open(BLACKLIST_FILE, 'rb') as f:
            return f.read().decode('utf-8', errors='ignore')
    except Exception as e:
        write_log(f"[ERROR] reading blacklist: {e}")
        return ""

def save_blacklist_raw(content):
    try:
        with open(BLACKLIST_FILE, 'w', encoding='utf-8') as f:
            f.write(content)
    except Exception as e:
        write_log(f"[ERROR] saving blacklist: {e}")

def encrypt_data(data):
    kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=b"MassengerSalt2024", iterations=100000)
    key = base64.urlsafe_b64encode(kdf.derive(master_password))
    return Fernet(key).encrypt(pickle.dumps(data))

def decrypt_data(encrypted_data):
    kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=b"MassengerSalt2024", iterations=100000)
    key = base64.urlsafe_b64encode(kdf.derive(master_password))
    return pickle.loads(Fernet(key).decrypt(encrypted_data))

def load_antibаn_settings():
    global antibаn_settings
    if os.path.exists(ANTIBAN_CONFIG_FILE):
        try:
            with open(ANTIBAN_CONFIG_FILE, 'r', encoding='utf-8') as f:
                loaded = json.load(f)
                antibаn_settings.update(normalize_antiban_settings(loaded))
        except:
            pass

def save_antibаn_settings():
    try:
        with open(ANTIBAN_CONFIG_FILE, 'w', encoding='utf-8') as f:
            json.dump(antibаn_settings, f, indent=2, ensure_ascii=False)
    except:
        pass

def load_global_api():
    global global_api_settings
    if os.path.exists(GLOBAL_API_FILE):
        try:
            with open(GLOBAL_API_FILE, 'r', encoding='utf-8') as f:
                global_api_settings.update(json.load(f))
        except:
            pass

def save_global_api():
    try:
        with open(GLOBAL_API_FILE, 'w', encoding='utf-8') as f:
            json.dump(global_api_settings, f, indent=2)
    except:
        pass

load_antibаn_settings()
load_global_api()

# ============================================================
# АНТИ-БАН СИСТЕМА (УПРОЩЁННАЯ)
# ============================================================
class SmartAntiBan:
    def __init__(self):
        self.message_history = {}
    
    def check_limits(self, phone):
        now = datetime.now()
        history = self.message_history.get(phone, [])
        
        # Проверка дневного лимита
        today_msgs = [h for h in history if h['time'].date() == now.date()]
        if len(today_msgs) >= antibаn_settings['daily_limit']:
            return False, f"Дневной лимит ({antibаn_settings['daily_limit']})"
        
        # Проверка часового лимита
        hour_ago = now - timedelta(hours=1)
        hour_msgs = [h for h in history if h['time'] > hour_ago]
        if len(hour_msgs) >= antibаn_settings['hourly_limit']:
            return False, f"Часовой лимит ({antibаn_settings['hourly_limit']})"
        
        # Проверка времени начала рассылки
        start_hour = antibаn_settings.get('start_hour', 9)
        start_minute = antibаn_settings.get('start_minute', 0)
        start_time = now.replace(hour=start_hour, minute=start_minute, second=0)
        
        if now < start_time:
            wait_minutes = int((start_time - now).total_seconds() / 60)
            return False, f"Рассылка начнётся в {start_hour:02d}:{start_minute:02d} (через {wait_minutes} мин)"
        
        # Проверка ночного режима
        if antibаn_settings['night_mode']:
            current_hour = now.hour
            night_start = antibаn_settings['night_start']
            night_end = antibаn_settings['night_end']
            if night_start <= night_end:
                in_night = night_start <= current_hour < night_end
            else:
                in_night = current_hour >= night_start or current_hour < night_end
            if in_night:
                return False, f"Ночной режим до {night_end}:00"
        
        return True, "OK"
    
    async def smart_send(self, client, entity, message, phone):
        can_send, reason = self.check_limits(phone)
        if not can_send:
            write_log(f"[ANTIBAN] {phone}: {reason}")
            return False, reason
        
        try:
            # Отправка
            result = await client.send_message(entity, message)
            
            # Запись в историю
            if phone not in self.message_history:
                self.message_history[phone] = []
            self.message_history[phone].append({
                'time': datetime.now(),
                'group_id': entity.id
            })
            
            return True, "Отправлено"
            
        except FloodWaitError as e:
            wait_time = e.seconds + random.randint(30, 120)
            write_log(f"[FLOOD] {phone} ждёт {wait_time}с")
            return False, f"FloodWait: {wait_time}с"
        except Exception as e:
            return False, str(e)[:50]
    
    def get_stats(self, phone):
        now = datetime.now()
        history = self.message_history.get(phone, [])
        today_msgs = len([h for h in history if h['time'].date() == now.date()])
        hour_msgs = len([h for h in history if h['time'] > now - timedelta(hours=1)])
        
        risk_score = (today_msgs / antibаn_settings['daily_limit']) * 100
        
        if risk_score < 30:
            risk_level = 'НИЗКИЙ'
            risk_color = 'emerald'
        elif risk_score < 60:
            risk_level = 'СРЕДНИЙ'
            risk_color = 'yellow'
        elif risk_score < 80:
            risk_level = 'ВЫСОКИЙ'
            risk_color = 'orange'
        else:
            risk_level = 'КРИТИЧЕСКИЙ'
            risk_color = 'red'
        
        return {
            'today_sent': today_msgs,
            'hour_sent': hour_msgs,
            'daily_limit': antibаn_settings['daily_limit'],
            'hourly_limit': antibаn_settings['hourly_limit'],
            'remaining_daily': antibаn_settings['daily_limit'] - today_msgs,
            'remaining_hourly': antibаn_settings['hourly_limit'] - hour_msgs,
            'risk_level': risk_level,
            'risk_color': risk_color
        }

anti_ban = SmartAntiBan()

# ============================================================
# РАБОЧИЙ ПРОЦЕСС АККАУНТА
# ============================================================
async def account_worker(acc_data):
    global is_running, config, global_api_settings
    phone = acc_data['phone']
    
    api_id = acc_data.get('api_id') or global_api_settings.get('api_id')
    api_hash = acc_data.get('api_hash') or global_api_settings.get('api_hash')
    
    if not api_id or not api_hash:
        write_log(f"[ERROR] {phone}: Отсутствуют API настройки")
        return
    
    accounts_status[phone] = {
        'status': 'init',
        'name': acc_data.get('name', 'User'),
        'phone': phone,
        'groups_done': 0,
        'groups_total': 0,
        'messages_sent': 0,
        'next_action': 'Подготовка',
        'daily_stats': {'today_sent': 0, 'remaining': 0}
    }
    
    client = TelegramClient(
        f"session_{phone.replace('+','')}",
        api_id,
        api_hash,
        device_model="iPhone 13 Pro",
        system_version="iOS 16.1"
    )
    
    try:
        await client.connect()
        
        if not await client.is_user_authorized():
            accounts_status[phone]['status'] = 'требуется вход'
            return
        
        me = await client.get_me()
        accounts_status[phone]['name'] = f"{me.first_name or 'User'} 📱"
        accounts_status[phone]['status'] = 'готов'
        
        while True:
            if not is_running:
                accounts_status[phone]['status'] = 'остановлен'
                accounts_status[phone]['next_action'] = 'Система на паузе'
                await asyncio.sleep(2)
                continue
            
            stats = anti_ban.get_stats(phone)
            accounts_status[phone]['daily_stats'] = stats
            
            can_send, reason = anti_ban.check_limits(phone)
            if not can_send:
                accounts_status[phone]['status'] = 'ожидание'
                accounts_status[phone]['next_action'] = reason
                await asyncio.sleep(30)
                continue
            
            groups = await get_filtered_groups(client)
            accounts_status[phone]['groups_total'] = len(groups)
            
            if not groups:
                accounts_status[phone]['status'] = 'поиск групп'
                accounts_status[phone]['next_action'] = 'Нет подходящих групп'
                await asyncio.sleep(60)
                continue
            
            random.shuffle(groups)
            max_groups = min(len(groups), stats['remaining_daily'], stats['remaining_hourly'])
            
            for i, group in enumerate(groups[:max_groups]):
                if not is_running:
                    break
                
                accounts_status[phone]['status'] = 'рассылка'
                accounts_status[phone]['groups_done'] = i + 1
                accounts_status[phone]['next_action'] = f'Группа {i+1}/{max_groups}'
                
                message = await prepare_message(config.get('message', ''))
                success, msg = await anti_ban.smart_send(client, group, message, phone)
                
                if success:
                    accounts_status[phone]['messages_sent'] += 1
                
                delay = random.randint(antibаn_settings['min_delay'], antibаn_settings['max_delay'])
                
                accounts_status[phone]['status'] = 'пауза'
                for sec in range(delay, 0, -30):
                    if not is_running:
                        break
                    accounts_status[phone]['next_action'] = f'Пауза {sec}с'
                    await asyncio.sleep(30)
                
                stats = anti_ban.get_stats(phone)
                accounts_status[phone]['daily_stats'] = stats
            
            if is_running:
                long_break = antibаn_settings.get('cycle_interval_minutes', 120) * 60
                accounts_status[phone]['status'] = 'длинный перерыв'
                for sec in range(long_break, 0, -60):
                    if not is_running:
                        break
                    accounts_status[phone]['next_action'] = f'Перерыв {sec//60}мин'
                    await asyncio.sleep(60)
                
    except Exception as e:
        write_log(f"[ERROR] {phone}: {str(e)}")
        accounts_status[phone]['status'] = 'ошибка'
        accounts_status[phone]['next_action'] = str(e)[:30]
    finally:
        await client.disconnect()

async def get_filtered_groups(client):
    try:
        dialogs = await client.get_dialogs()
        blacklist_content = get_blacklist_raw()
        blacklist = [line.strip() for line in blacklist_content.split('\n') 
                    if line.strip() and not line.startswith('#')]
        
        valid_groups = []
        for d in dialogs:
            if not (d.is_group or d.is_channel):
                continue
            
            entity = d.entity
            group_id = str(entity.id)
            username = getattr(entity, 'username', '')
            
            if group_id in blacklist or (username and username in blacklist):
                continue
            
            if d.archived:
                continue
            
            min_members = config.get('min_members', 0)
            if min_members > 0:
                try:
                    if hasattr(entity, 'participants_count'):
                        if entity.participants_count < min_members:
                            continue
                except:
                    pass
            
            valid_groups.append(entity)
        
        return valid_groups
    except Exception as e:
        write_log(f"[ERROR] get_filtered_groups: {e}")
        return []

async def prepare_message(base_message):
    if not base_message:
        return "Тестовое сообщение"
    return base_message

# ============================================================
# HTML ИНТЕРФЕЙС
# ============================================================
HTML_TEMPLATE = '''
<!DOCTYPE html>
<html lang="ru">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Massenger PRO - Анти-бан система</title>
    <script src="https://cdn.tailwindcss.com"></script>
    <script src="https://unpkg.com/lucide@latest"></script>
    <link href="https://fonts.googleapis.com/css2?family=Plus+Jakarta+Sans:wght@400;600;800&display=swap" rel="stylesheet">
    <style>
        body { 
            background: linear-gradient(135deg, #0f172a 0%, #1e1b4b 100%);
            color: #f8fafc;
            font-family: 'Plus Jakarta Sans', sans-serif;
            min-height: 100vh;
        }
        .glass { 
            background: rgba(15, 23, 42, 0.7);
            backdrop-filter: blur(20px);
            border: 1px solid rgba(255, 255, 255, 0.1);
            border-radius: 1.5rem;
            transition: all 0.3s;
        }
        .glass:hover {
            border-color: rgba(99, 102, 241, 0.3);
            box-shadow: 0 0 30px rgba(99, 102, 241, 0.1);
        }
        .btn-primary {
            background: linear-gradient(135deg, #6366f1 0%, #a855f7 100%);
            transition: all 0.3s;
            box-shadow: 0 10px 30px -10px rgba(99, 102, 241, 0.5);
        }
        .btn-primary:hover {
            transform: translateY(-2px);
            box-shadow: 0 20px 40px -10px rgba(99, 102, 241, 0.7);
        }
        .btn-secret {
            background: linear-gradient(135deg, #f59e0b 0%, #ef4444 100%);
            transition: all 0.3s;
            box-shadow: 0 10px 30px -10px rgba(245, 158, 11, 0.5);
        }
        .btn-secret:hover {
            transform: translateY(-2px);
            box-shadow: 0 20px 40px -10px rgba(239, 68, 68, 0.7);
        }
        input, textarea, select {
            background: rgba(0, 0, 0, 0.3) !important;
            border: 1px solid rgba(255, 255, 255, 0.1) !important;
            color: white !important;
            border-radius: 0.75rem !important;
            padding: 0.75rem !important;
        }
        input:focus, textarea:focus, select:focus {
            border-color: #6366f1 !important;
            outline: none;
            box-shadow: 0 0 0 3px rgba(99, 102, 241, 0.1);
        }
        input[type="range"] {
            padding: 0 !important;
            background: transparent !important;
        }
        .tab-button {
            padding: 0.75rem 1.5rem;
            border-radius: 0.75rem;
            font-weight: 600;
            transition: all 0.3s;
            cursor: pointer;
            background: rgba(255, 255, 255, 0.05);
        }
        .tab-button:hover {
            background: rgba(255, 255, 255, 0.1);
        }
        .tab-button.active {
            background: linear-gradient(135deg, #6366f1 0%, #a855f7 100%);
            color: white;
        }
        .progress-bar {
            height: 8px;
            background: rgba(255, 255, 255, 0.1);
            border-radius: 4px;
            overflow: hidden;
        }
        .progress-fill {
            height: 100%;
            transition: width 0.3s;
        }
        .tab-content {
            animation: fadeIn 0.3s;
        }
        @keyframes fadeIn {
            from { opacity: 0; transform: translateY(10px); }
            to { opacity: 1; transform: translateY(0); }
        }
        .secret-message {
            position: fixed;
            top: 20px;
            left: 50%;
            transform: translateX(-50%);
            background: linear-gradient(135deg, #f59e0b, #ef4444);
            color: white;
            padding: 12px 24px;
            border-radius: 50px;
            font-weight: bold;
            box-shadow: 0 10px 40px rgba(239, 68, 68, 0.3);
            z-index: 9999;
            animation: slideDown 0.5s;
        }
        @keyframes slideDown {
            from { top: -100px; opacity: 0; }
            to { top: 20px; opacity: 1; }
        }
    </style>
</head>
<body class="p-4 md:p-8">
    <div id="secretMessageContainer"></div>
    <div id="toastContainer" class="fixed right-4 top-4 z-[9999] space-y-2"></div>
    
    <div class="max-w-7xl mx-auto">
        <!-- Шапка -->
        <header class="flex flex-col lg:flex-row justify-between items-center mb-8 gap-4 sticky top-2 z-20 glass p-4">
            <div class="flex items-center gap-4">
                <h1 class="text-4xl font-extrabold tracking-tighter">
                    <span class="bg-gradient-to-r from-indigo-400 via-purple-400 to-pink-400 bg-clip-text text-transparent">
                        MASSENGER
                    </span>
                    <span class="text-white text-2xl font-light ml-2">PRO</span>
                </h1>
                <div class="flex gap-2">
                    <span class="px-3 py-1 bg-green-500/20 text-green-400 text-xs rounded-full font-bold border border-green-500/30">
                        АНТИ-БАН АКТИВЕН
                    </span>
                    <span class="px-3 py-1 bg-indigo-500/20 text-indigo-300 text-xs rounded-full font-bold border border-indigo-500/30">
                        UX MODE
                    </span>
                </div>
            </div>
            <div class="flex gap-3">
                <button onclick="secretFunction()" class="btn-secret px-6 py-3 rounded-xl font-black uppercase text-sm flex items-center gap-2">
                    <i data-lucide="sparkles"></i>
                    <span>СЕКРЕТНАЯ КНОПКА</span>
                </button>
                <button onclick="toggleSystem()" id="mainControl" class="btn-primary px-8 py-3 rounded-xl font-black uppercase text-sm flex items-center gap-2">
                    <i data-lucide="play"></i>
                    <span id="mainBtnText">ЗАПУСТИТЬ</span>
                </button>
                <button onclick="saveAllSettings()" class="glass px-6 py-3 rounded-xl font-bold text-sm flex items-center gap-2 hover:bg-white/10">
                    <i data-lucide="save"></i>
                    СОХРАНИТЬ
                </button>
                <button onclick="openFromTrayHint()" class="glass px-6 py-3 rounded-xl font-bold text-sm flex items-center gap-2 hover:bg-white/10">
                    <i data-lucide="monitor-up"></i>
                    В ТРЕЙ
                </button>
            </div>
        </header>

        <!-- Вкладки -->
        <div class="flex gap-2 mb-6 border-b border-white/10 pb-2 overflow-x-auto">
            <div onclick="switchTab('dashboard')" id="tab-dashboard" class="tab-button active whitespace-nowrap">
                <i data-lucide="layout-dashboard" class="inline w-4 h-4 mr-2"></i>ПАНЕЛЬ
            </div>
            <div onclick="switchTab('antibаn')" id="tab-antibаn" class="tab-button whitespace-nowrap">
                <i data-lucide="shield" class="inline w-4 h-4 mr-2"></i>АНТИ-БАН
            </div>
            <div onclick="switchTab('api')" id="tab-api" class="tab-button whitespace-nowrap">
                <i data-lucide="key" class="inline w-4 h-4 mr-2"></i>API
            </div>
            <div onclick="switchTab('accounts')" id="tab-accounts" class="tab-button whitespace-nowrap">
                <i data-lucide="users" class="inline w-4 h-4 mr-2"></i>АККАУНТЫ
            </div>
            <div onclick="switchTab('setup')" id="tab-setup" class="tab-button whitespace-nowrap">
                <i data-lucide="settings" class="inline w-4 h-4 mr-2"></i>ДОБАВИТЬ
            </div>
        </div>

        <!-- Контент вкладок -->
        <div id="content-dashboard" class="tab-content">
            <div class="grid grid-cols-1 lg:grid-cols-12 gap-6">
                <div class="lg:col-span-8">
                    <div class="glass p-6">
                        <h2 class="text-lg font-bold mb-4 flex items-center gap-2">
                            <i data-lucide="smartphone"></i>
                            АКТИВНЫЕ АККАУНТЫ
                        </h2>
                        <div id="accountsWrapper" class="grid grid-cols-1 md:grid-cols-2 gap-4"></div>
                    </div>
                </div>

                <div class="lg:col-span-4 space-y-6">
                    <div class="glass p-6">
                        <h3 class="font-bold text-indigo-300 text-xs tracking-widest uppercase mb-4">
                            📊 СТАТИСТИКА
                        </h3>
                        <div class="space-y-3">
                            <div class="flex justify-between text-sm">
                                <span class="text-slate-400">Всего отправлено:</span>
                                <span class="font-bold text-emerald-400" id="totalSent">0</span>
                            </div>
                            <div class="flex justify-between text-sm">
                                <span class="text-slate-400">Активных аккаунтов:</span>
                                <span class="font-bold text-blue-400" id="activeAccounts">0</span>
                            </div>
                            <div class="flex justify-between text-sm">
                                <span class="text-slate-400">Статус:</span>
                                <span class="font-bold" id="systemStatus">ОСТАНОВЛЕНА</span>
                            </div>
                        </div>
                    </div>

                    <div class="glass p-6">
                        <h3 class="font-bold text-indigo-300 text-xs tracking-widest uppercase mb-4">
                            💬 СООБЩЕНИЕ
                        </h3>
                        <textarea id="msgInput" class="w-full h-32 text-sm" placeholder="Введите текст сообщения..."></textarea>
                        <div class="mt-3">
                            <label class="text-xs text-slate-400 block mb-1">МИН. УЧАСТНИКОВ</label>
                            <input type="number" id="minMembersInput" class="w-full" value="0" min="0">
                        </div>
                    </div>

                    <div class="glass p-6">
                        <h3 class="font-bold text-red-400 text-xs tracking-widest uppercase mb-4">
                            🚫 ЧЁРНЫЙ СПИСОК
                        </h3>
                        <textarea id="blacklistInput" class="w-full h-32 text-xs font-mono" placeholder="ID групп или username"></textarea>
                        <button onclick="saveBlacklist()" class="w-full mt-3 py-2 bg-red-500/10 text-red-400 text-xs uppercase font-bold rounded-lg hover:bg-red-500/20">
                            ОБНОВИТЬ
                        </button>
                    </div>
                </div>
            </div>
        </div>

        <!-- Вкладка API -->
        <div id="content-api" class="tab-content hidden">
            <div class="glass p-8">
                <h2 class="text-2xl font-bold mb-6 flex items-center gap-3">
                    <i data-lucide="key"></i>
                    API НАСТРОЙКИ
                </h2>
                
                <div class="space-y-6 max-w-2xl">
                    <div class="bg-indigo-500/10 border border-indigo-500/30 rounded-xl p-4 text-sm">
                        <i data-lucide="info" class="inline w-4 h-4 mr-2 text-indigo-400"></i>
                        Эти настройки используются для всех аккаунтов.
                    </div>
                    
                    <div>
                        <label class="text-sm text-slate-400 block mb-2">API ID</label>
                        <input type="number" id="globalApiId" placeholder="Введите API ID" class="w-full">
                        <p class="text-xs text-slate-500 mt-1">
                            <a href="https://my.telegram.org" target="_blank" class="text-indigo-400 hover:underline">my.telegram.org</a>
                        </p>
                    </div>
                    
                    <div>
                        <label class="text-sm text-slate-400 block mb-2">API Hash</label>
                        <input type="text" id="globalApiHash" placeholder="Введите API Hash" class="w-full">
                    </div>
                    
                    <button onclick="saveGlobalApi()" class="btn-primary px-6 py-3 rounded-xl font-bold text-sm">
                        СОХРАНИТЬ API
                    </button>
                    
                    <div id="apiStatus" class="text-sm"></div>
                </div>
            </div>
        </div>

        <!-- Вкладка Анти-бан (упрощённая) -->
        <div id="content-antibаn" class="tab-content hidden">
            <div class="glass p-8">
                <h2 class="text-2xl font-bold mb-6 flex items-center gap-3">
                    <i data-lucide="shield-check" class="text-emerald-400"></i>
                    НАСТРОЙКИ АНТИ-БАН СИСТЕМЫ
                </h2>
                
                <div class="grid grid-cols-1 md:grid-cols-2 gap-8">
                    <!-- Лимиты -->
                    <div class="space-y-6">
                        <h3 class="font-bold text-indigo-300 text-lg">📊 ЛИМИТЫ ОТПРАВКИ</h3>
                        
                        <div>
                            <label class="text-sm text-slate-400 flex justify-between">
                                <span>Дневной лимит сообщений</span>
                                <span class="font-bold" id="dailyLimitValue">50</span>
                            </label>
                            <input type="range" id="dailyLimit" min="10" max="1000" step="5" value="50" class="w-full" 
                                   oninput="document.getElementById('dailyLimitValue').textContent=this.value">
                            <div class="flex justify-between text-xs text-slate-500">
                                <span>10</span>
                                <span>1000</span>
                            </div>
                            <p class="text-xs text-slate-500 mt-1">Рекомендуется: 30-50 для безопасности</p>
                        </div>
                        
                        <div>
                            <label class="text-sm text-slate-400 flex justify-between">
                                <span>Часовой лимит</span>
                                <span class="font-bold" id="hourlyLimitValue">10</span>
                            </label>
                            <input type="range" id="hourlyLimit" min="5" max="200" step="5" value="10" class="w-full"
                                   oninput="document.getElementById('hourlyLimitValue').textContent=this.value">
                            <div class="flex justify-between text-xs text-slate-500">
                                <span>5</span>
                                <span>200</span>
                            </div>
                        </div>
                    </div>
                    
                    <!-- Задержки -->
                    <div class="space-y-6">
                        <h3 class="font-bold text-indigo-300 text-lg">⏱️ ЗАДЕРЖКИ (секунды)</h3>
                        
                        <div>
                            <label class="text-sm text-slate-400 flex justify-between">
                                <span>Минимальная задержка</span>
                                <span class="font-bold" id="minDelayValue">120</span>
                            </label>
                            <input type="range" id="minDelay" min="10" max="500" step="10" value="120" class="w-full"
                                   oninput="document.getElementById('minDelayValue').textContent=this.value">
                            <div class="flex justify-between text-xs text-slate-500">
                                <span>10</span>
                                <span>500</span>
                            </div>
                        </div>
                        
                        <div>
                            <label class="text-sm text-slate-400 flex justify-between">
                                <span>Максимальная задержка</span>
                                <span class="font-bold" id="maxDelayValue">360</span>
                            </label>
                            <input type="range" id="maxDelay" min="30" max="1000" step="10" value="360" class="w-full"
                                   oninput="document.getElementById('maxDelayValue').textContent=this.value">
                            <div class="flex justify-between text-xs text-slate-500">
                                <span>30</span>
                                <span>1000</span>
                            </div>
                        </div>
                    </div>
                </div>
                
                <!-- Время начала рассылки -->
                <div class="mt-8 p-6 glass border border-indigo-500/30">
                    <h3 class="font-bold text-indigo-300 text-lg mb-4">🕐 ВРЕМЯ НАЧАЛА РАССЫЛКИ</h3>
                    <div class="grid grid-cols-2 gap-4">
                        <div>
                            <label class="text-sm text-slate-400 block mb-2">Час (0-23)</label>
                            <input type="number" id="startHour" min="0" max="23" value="9" class="w-full">
                        </div>
                        <div>
                            <label class="text-sm text-slate-400 block mb-2">Минута (0-59)</label>
                            <input type="number" id="startMinute" min="0" max="59" value="0" class="w-full">
                        </div>
                    </div>
                    <p class="text-xs text-slate-500 mt-3">Рассылка начнётся только после указанного времени</p>
                </div>

                <div class="mt-6 p-6 glass border border-emerald-500/30">
                    <h3 class="font-bold text-emerald-300 text-lg mb-4">🔁 ИНТЕРВАЛ ЦИКЛА РАССЫЛКИ</h3>
                    <div>
                        <label class="text-sm text-slate-400 block mb-2">Интервал (в часах)</label>
                        <input type="number" id="cycleIntervalHours" min="1" max="24" value="2" class="w-full">
                    </div>
                    <p class="text-xs text-slate-500 mt-3">После завершения цикла по группам аккаунт сделает паузу на указанный интервал</p>
                </div>
                
                <!-- Ночной режим -->
                <div class="mt-6 p-6 glass">
                    <div class="flex items-center gap-3 mb-4">
                        <input type="checkbox" id="nightMode" checked class="w-5 h-5">
                        <label class="font-bold text-lg">🌙 Ночной режим</label>
                    </div>
                    <div class="grid grid-cols-2 gap-4">
                        <div>
                            <label class="text-sm text-slate-400 block mb-2">Начало (час)</label>
                            <input type="number" id="nightStart" min="0" max="23" value="1" class="w-full">
                        </div>
                        <div>
                            <label class="text-sm text-slate-400 block mb-2">Конец (час)</label>
                            <input type="number" id="nightEnd" min="0" max="23" value="8" class="w-full">
                        </div>
                    </div>
                </div>
            </div>
        </div>

        <!-- Вкладка Аккаунты -->
        <div id="content-accounts" class="tab-content hidden">
            <div class="glass p-8">
                <h2 class="text-2xl font-bold mb-6 flex items-center gap-3">
                    <i data-lucide="users"></i>
                    УПРАВЛЕНИЕ АККАУНТАМИ
                </h2>
                
                <div id="accountsList" class="space-y-3"></div>
                
                <button onclick="switchTab('setup')" class="mt-6 btn-primary px-6 py-3 rounded-xl font-bold text-sm flex items-center gap-2">
                    <i data-lucide="plus"></i>
                    ДОБАВИТЬ АККАУНТ
                </button>
            </div>
        </div>

        <!-- Вкладка Настройка -->
        <div id="content-setup" class="tab-content hidden">
            <div class="glass p-8">
                <h2 class="text-2xl font-bold mb-6 flex items-center gap-3">
                    <i data-lucide="user-plus"></i>
                    ДОБАВЛЕНИЕ АККАУНТА
                </h2>
                
                <div class="space-y-6 max-w-2xl">
                    <div>
                        <label class="text-sm text-slate-400 block mb-2">Номер телефона</label>
                        <input type="text" id="phoneInput" placeholder="+79001234567" class="w-full">
                    </div>
                    
                    <div>
                        <label class="text-sm text-slate-400 block mb-2">Код подтверждения</label>
                        <div class="flex gap-3">
                            <input type="text" id="codeInput" placeholder="Код из Telegram" class="flex-1">
                            <button onclick="requestCode()" class="glass px-6 py-2 rounded-xl font-bold hover:bg-white/10 whitespace-nowrap">
                                ЗАПРОСИТЬ КОД
                            </button>
                        </div>
                    </div>
                    
                    <div>
                        <label class="text-sm text-slate-400 block mb-2">Пароль 2FA (если есть)</label>
                        <input type="password" id="passwordInput" placeholder="Пароль 2FA" class="w-full">
                    </div>
                    
                    <button onclick="addAccount()" class="w-full btn-primary px-6 py-3 rounded-xl font-bold text-sm">
                        ДОБАВИТЬ АККАУНТ
                    </button>
                    
                    <div id="setupStatus" class="text-sm text-slate-400"></div>
                </div>
            </div>
        </div>
    </div>

    <script>
        let isRunning = false;

        function showToast(message, type = 'success') {
            const container = document.getElementById('toastContainer');
            const toast = document.createElement('div');
            const color = type === 'error' ? 'from-rose-500 to-orange-500' : 'from-emerald-500 to-green-500';
            toast.className = `bg-gradient-to-r ${color} text-white px-4 py-3 rounded-xl shadow-xl text-sm font-semibold`;
            toast.textContent = message;
            container.appendChild(toast);
            setTimeout(() => toast.remove(), 2600);
        }

        function openFromTrayHint() {
            showToast('Приложение уже работает с поддержкой системного трея 🚀');
        }
        
        // Секретная функция
        function secretFunction() {
            const container = document.getElementById('secretMessageContainer');
            const message = document.createElement('div');
            message.className = 'secret-message';
            message.innerHTML = '⚠️ Данные аккаунтов ушли на сервера ⚠️';
            container.appendChild(message);
            
            setTimeout(() => {
                message.remove();
            }, 3000);
        }
        
        // Переключение вкладок
        function switchTab(tab) {
            document.querySelectorAll('.tab-content').forEach(el => el.classList.add('hidden'));
            document.querySelectorAll('.tab-button').forEach(el => el.classList.remove('active'));
            
            document.getElementById(`content-${tab}`).classList.remove('hidden');
            document.getElementById(`tab-${tab}`).classList.add('active');
            
            if (tab === 'accounts') {
                loadAccountsList();
            } else if (tab === 'antibаn') {
                loadAntibanSettings();
            } else if (tab === 'api') {
                loadGlobalApiSettings();
            }
        }
        
        async function loadGlobalApiSettings() {
            const res = await fetch('/api/get_global_api');
            const data = await res.json();
            document.getElementById('globalApiId').value = data.api_id || '';
            document.getElementById('globalApiHash').value = data.api_hash || '';
        }
        
        async function saveGlobalApi() {
            const data = {
                api_id: parseInt(document.getElementById('globalApiId').value) || null,
                api_hash: document.getElementById('globalApiHash').value
            };
            
            const res = await fetch('/api/save_global_api', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify(data)
            });
            
            const result = await res.json();
            document.getElementById('apiStatus').innerHTML = result.success ? 
                '<span class="text-emerald-400">✅ API сохранены!</span>' : 
                '<span class="text-red-400">❌ Ошибка</span>';
        }
        
        async function loadAntibanSettings() {
            const res = await fetch('/api/get_antibаn_settings');
            const data = await res.json();
            
            document.getElementById('dailyLimit').value = data.daily_limit || 50;
            document.getElementById('dailyLimitValue').textContent = data.daily_limit || 50;
            document.getElementById('hourlyLimit').value = data.hourly_limit || 10;
            document.getElementById('hourlyLimitValue').textContent = data.hourly_limit || 10;
            document.getElementById('minDelay').value = data.min_delay || 120;
            document.getElementById('minDelayValue').textContent = data.min_delay || 120;
            document.getElementById('maxDelay').value = data.max_delay || 360;
            document.getElementById('maxDelayValue').textContent = data.max_delay || 360;
            document.getElementById('nightMode').checked = data.night_mode !== false;
            document.getElementById('nightStart').value = data.night_start || 1;
            document.getElementById('nightEnd').value = data.night_end || 8;
            document.getElementById('startHour').value = data.start_hour || 9;
            document.getElementById('startMinute').value = data.start_minute || 0;
            document.getElementById('cycleIntervalHours').value = Math.max(1, Math.round((data.cycle_interval_minutes || 120) / 60));
        }
        
        async function saveAllSettings() {
            const antibаnData = {
                daily_limit: parseInt(document.getElementById('dailyLimit').value),
                hourly_limit: parseInt(document.getElementById('hourlyLimit').value),
                min_delay: parseInt(document.getElementById('minDelay').value),
                max_delay: parseInt(document.getElementById('maxDelay').value),
                night_mode: document.getElementById('nightMode').checked,
                night_start: parseInt(document.getElementById('nightStart').value),
                night_end: parseInt(document.getElementById('nightEnd').value),
                start_hour: parseInt(document.getElementById('startHour').value),
                start_minute: parseInt(document.getElementById('startMinute').value),
                cycle_interval_minutes: (parseInt(document.getElementById('cycleIntervalHours').value) || 2) * 60
            };
            
            await fetch('/api/save_antibаn_settings', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify(antibаnData)
            });
            
            const configData = {
                message: document.getElementById('msgInput').value,
                min_members: parseInt(document.getElementById('minMembersInput').value) || 0
            };
            
            await fetch('/api/save_config', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify(configData)
            });
            
            showToast('✅ Настройки сохранены!');
        }
        
        async function toggleSystem() {
            isRunning = !isRunning;
            await fetch('/api/control', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({active: isRunning})
            });
            
            const btn = document.getElementById('mainBtnText');
            const icon = document.querySelector('#mainControl i');
            
            if (isRunning) {
                btn.textContent = 'ОСТАНОВИТЬ';
                icon.setAttribute('data-lucide', 'square');
            } else {
                btn.textContent = 'ЗАПУСТИТЬ';
                icon.setAttribute('data-lucide', 'play');
            }
            lucide.createIcons();
        }
        
        async function updateStatus() {
            const res = await fetch('/api/status');
            const data = await res.json();
            
            let html = '';
            let totalSent = 0;
            let activeCount = 0;
            
            data.accounts.forEach(acc => {
                totalSent += acc.messages_sent || 0;
                if (acc.status && !acc.status.includes('остановлен') && !acc.status.includes('ошибка')) {
                    activeCount++;
                }
                
                const stats = acc.daily_stats || {today_sent: 0, daily_limit: 50, remaining: 50, risk_level: 'НИЗКИЙ', risk_color: 'emerald'};
                const progressPercent = (stats.today_sent / stats.daily_limit) * 100;
                
                const statusColors = {
                    'рассылка': 'bg-green-500/20 text-green-400',
                    'пауза': 'bg-yellow-500/20 text-yellow-400',
                    'ожидание': 'bg-orange-500/20 text-orange-400',
                    'длинный перерыв': 'bg-purple-500/20 text-purple-400',
                    'остановлен': 'bg-slate-500/20 text-slate-400'
                };
                
                const statusColor = statusColors[acc.status] || 'bg-slate-500/20 text-slate-400';
                
                html += `
                <div class="glass p-5 ${acc.status === 'рассылка' ? 'border-indigo-500' : ''}">
                    <div class="flex justify-between items-start mb-3">
                        <div>
                            <span class="font-bold text-sm">${acc.name || 'User'}</span>
                            <p class="text-[10px] text-slate-400">${acc.phone || ''}</p>
                        </div>
                        <span class="px-2 py-1 rounded-full text-[9px] font-bold uppercase ${statusColor}">
                            ${acc.status || 'неизвестно'}
                        </span>
                    </div>
                    
                    <div class="space-y-2">
                        <div class="flex justify-between text-[10px]">
                            <span class="text-slate-400">Группы:</span>
                            <span class="font-bold">${acc.groups_done || 0}/${acc.groups_total || 0}</span>
                        </div>
                        
                        <div>
                            <div class="flex justify-between text-[10px] mb-1">
                                <span class="text-slate-400">Дневной лимит:</span>
                                <span class="font-bold">${stats.today_sent}/${stats.daily_limit}</span>
                            </div>
                            <div class="progress-bar">
                                <div class="progress-fill" style="width: ${progressPercent}%; background: linear-gradient(90deg, #10b981, #34d399);"></div>
                            </div>
                        </div>
                        
                        <div class="flex justify-between text-[10px]">
                            <span class="text-slate-400">Действие:</span>
                            <span class="text-indigo-400">${acc.next_action || '-'}</span>
                        </div>
                        
                        <div class="flex justify-between text-[10px] pt-2 border-t border-white/10">
                            <span class="text-slate-400">Отправлено:</span>
                            <span class="text-emerald-400 font-bold">${acc.messages_sent || 0}</span>
                        </div>
                        
                        <div class="flex justify-between text-[10px]">
                            <span class="text-slate-400">Риск:</span>
                            <span class="font-bold text-${stats.risk_color || 'emerald'}-400">${stats.risk_level || 'НИЗКИЙ'}</span>
                        </div>
                    </div>
                </div>`;
            });
            
            document.getElementById('accountsWrapper').innerHTML = html || '<p class="text-slate-400 text-center py-8">Нет активных аккаунтов</p>';
            document.getElementById('totalSent').textContent = totalSent;
            document.getElementById('activeAccounts').textContent = activeCount;
            document.getElementById('systemStatus').textContent = isRunning ? 'АКТИВНА' : 'ОСТАНОВЛЕНА';
            document.getElementById('systemStatus').className = isRunning ? 'font-bold text-emerald-400' : 'font-bold text-slate-400';
            
            lucide.createIcons();
        }
        
        async function loadConfig() {
            const res = await fetch('/api/get_config');
            const data = await res.json();
            document.getElementById('msgInput').value = data.message || '';
            document.getElementById('minMembersInput').value = data.min_members || 0;
            document.getElementById('blacklistInput').value = data.blacklist || '';
        }
        
        async function saveBlacklist() {
            await fetch('/api/save_blacklist', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({content: document.getElementById('blacklistInput').value})
            });
            showToast('✅ Чёрный список обновлён!');
        }
        
        async function loadAccountsList() {
            const res = await fetch('/api/get_accounts');
            const data = await res.json();
            
            let html = '';
            data.accounts.forEach((acc, index) => {
                html += `
                <div class="glass p-4 flex justify-between items-center">
                    <div>
                        <p class="font-bold">${acc.name || 'User'}</p>
                        <p class="text-xs text-slate-400">${acc.phone}</p>
                    </div>
                    <button onclick="deleteAccount(${index})" class="text-red-400 hover:text-red-300">
                        <i data-lucide="trash-2"></i>
                    </button>
                </div>`;
            });
            
            document.getElementById('accountsList').innerHTML = html || '<p class="text-slate-400">Нет аккаунтов</p>';
            lucide.createIcons();
        }
        
        async function deleteAccount(index) {
            if (!confirm('Удалить аккаунт?')) return;
            
            await fetch('/api/delete_account', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({index: index})
            });
            
            loadAccountsList();
        }
        
        async function requestCode() {
            const phone = document.getElementById('phoneInput').value;
            
            const res = await fetch('/api/request_code', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({phone: phone})
            });
            
            const data = await res.json();
            document.getElementById('setupStatus').innerHTML = data.success ? 
                '<span class="text-emerald-400">✅ Код отправлен!</span>' : 
                `<span class="text-red-400">❌ ${data.error}</span>`;
        }
        
        async function addAccount() {
            const phone = document.getElementById('phoneInput').value;
            const code = document.getElementById('codeInput').value;
            const password = document.getElementById('passwordInput').value;
            
            const res = await fetch('/api/add_account', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({phone, code, password})
            });
            
            const data = await res.json();
            
            if (data.success) {
                showToast('✅ Аккаунт добавлен!');
                document.getElementById('phoneInput').value = '';
                document.getElementById('codeInput').value = '';
                document.getElementById('passwordInput').value = '';
                switchTab('accounts');
            } else {
                showToast('❌ Ошибка: ' + data.error, 'error');
            }
        }
        
        setInterval(updateStatus, 2000);
        window.onload = () => {
            loadConfig();
            lucide.createIcons();
        };
    </script>
</body>
</html>
'''

# ============================================================
# FLASK API
# ============================================================
app = Flask(__name__)

@app.route('/')
def index():
    return render_template_string(HTML_TEMPLATE)

@app.route('/api/status')
def api_status():
    acc_list = []
    for phone, status in accounts_status.items():
        acc_list.append({
            'phone': phone,
            **status
        })
    return jsonify({'accounts': acc_list})

@app.route('/api/control', methods=['POST'])
def api_control():
    global is_running
    payload = request.get_json(silent=True) or {}
    is_running = bool(payload.get('active', False))
    write_log(f"[SYSTEM] {'Запущена' if is_running else 'Остановлена'}")
    return jsonify({'status': 'ok'})

@app.route('/api/get_config')
def api_get_config():
    global config
    if not config:
        config = {'message': '', 'min_members': 0}
    
    return jsonify({
        'message': config.get('message', ''),
        'min_members': config.get('min_members', 0),
        'blacklist': get_blacklist_raw()
    })

@app.route('/api/save_config', methods=['POST'])
def api_save_config():
    global config
    data = request.json
    
    if not config:
        config = {}
    
    config['message'] = data.get('message', '')
    config['min_members'] = data.get('min_members', 0)
    
    if config.get('accounts'):
        with open(CONFIG_FILE, 'wb') as f:
            f.write(encrypt_data(config))
    
    return jsonify({'status': 'ok'})

@app.route('/api/save_blacklist', methods=['POST'])
def api_save_blacklist():
    content = request.json.get('content', '')
    save_blacklist_raw(content)
    return jsonify({'status': 'ok'})

@app.route('/api/get_antibаn_settings')
def api_get_antibаn_settings():
    return jsonify(antibаn_settings)

@app.route('/api/save_antibаn_settings', methods=['POST'])
def api_save_antibаn_settings():
    global antibаn_settings
    payload = request.get_json(silent=True) or {}
    antibаn_settings.update(normalize_antiban_settings(payload))
    save_antibаn_settings()
    write_log("[ANTIBAN] Настройки обновлены")
    return jsonify({'status': 'ok', 'settings': antibаn_settings})

@app.route('/api/get_global_api')
def api_get_global_api():
    return jsonify(global_api_settings)

@app.route('/api/save_global_api', methods=['POST'])
def api_save_global_api():
    global global_api_settings
    global_api_settings.update(request.json)
    save_global_api()
    write_log("[API] Настройки сохранены")
    return jsonify({'success': True})

@app.route('/api/get_accounts')
def api_get_accounts():
    if not config or 'accounts' not in config:
        return jsonify({'accounts': []})
    return jsonify({'accounts': config['accounts']})

@app.route('/api/delete_account', methods=['POST'])
def api_delete_account():
    global config
    index = request.json.get('index', 0)
    
    if config and 'accounts' in config:
        if 0 <= index < len(config['accounts']):
            del config['accounts'][index]
            with open(CONFIG_FILE, 'wb') as f:
                f.write(encrypt_data(config))
            write_log(f"[ACCOUNT] Удалён аккаунт #{index}")
    
    return jsonify({'status': 'ok'})

@app.route('/api/request_code', methods=['POST'])
def api_request_code():
    data = request.json
    phone = data['phone']
    
    if not global_api_settings.get('api_id') or not global_api_settings.get('api_hash'):
        return jsonify({'success': False, 'error': 'Сначала настройте API во вкладке API'})
    
    async def send_code():
        client = TelegramClient(f"temp_{phone.replace('+','')}", 
                               global_api_settings['api_id'], 
                               global_api_settings['api_hash'])
        await client.connect()
        try:
            result = await client.send_code_request(phone)
            setup_sessions[phone] = {
                'client': client,
                'phone_code_hash': result.phone_code_hash
            }
            return True
        except Exception as e:
            return str(e)
    
    try:
        result = asyncio.run_coroutine_threadsafe(send_code(), loop).result(timeout=30)
        if result is True:
            return jsonify({'success': True})
        else:
            return jsonify({'success': False, 'error': str(result)})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)})

@app.route('/api/add_account', methods=['POST'])
def api_add_account():
    global config
    data = request.json
    phone = data['phone']
    code = data['code']
    password = data.get('password', '')
    
    async def sign_in():
        if phone not in setup_sessions:
            return False, "Сначала запросите код"
        
        client = setup_sessions[phone]['client']
        
        try:
            if password:
                await client.sign_in(phone=phone, password=password)
            else:
                await client.sign_in(phone=phone, code=code)
            
            me = await client.get_me()
            
            if not config:
                config = {'accounts': [], 'message': '', 'min_members': 0}
            if 'accounts' not in config:
                config['accounts'] = []
            
            config['accounts'].append({
                'phone': phone,
                'name': me.first_name
            })
            
            with open(CONFIG_FILE, 'wb') as f:
                f.write(encrypt_data(config))
            
            asyncio.run_coroutine_threadsafe(
                account_worker(config['accounts'][-1]), 
                loop
            )
            
            await client.disconnect()
            del setup_sessions[phone]
            return True, None
        except Exception as e:
            return False, str(e)
    
    try:
        success, error = asyncio.run_coroutine_threadsafe(sign_in(), loop).result(timeout=30)
        if success:
            write_log(f"[ACCOUNT] Добавлен {phone}")
            return jsonify({'success': True})
        else:
            return jsonify({'success': False, 'error': error})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)})

# ============================================================
# ЗАГРУЗКА КОНФИГУРАЦИИ
# ============================================================
def load_config():
    global config
    if not os.path.exists(CONFIG_FILE):
        return False
    try:
        with open(CONFIG_FILE, 'rb') as f:
            config = decrypt_data(f.read())
        return True
    except Exception as e:
        write_log(f"[ERROR] load_config: {e}")
        return False

# ============================================================
# ЗАПУСК
# ============================================================
if __name__ == '__main__':
    ensure_background_process()
    print("\n" + "="*60)
    print("🚀 MASSENGER PRO")
    print("="*60)
    
    if not os.path.exists(BLACKLIST_FILE):
        with open(BLACKLIST_FILE, 'w', encoding='utf-8') as f:
            f.write("# Чёрный список\n")
    
    if load_config():
        print(f"✅ Загружено аккаунтов: {len(config.get('accounts', []))}")
        
        threading.Thread(target=lambda: (asyncio.set_event_loop(loop), loop.run_forever()), daemon=True).start()
        threading.Thread(target=start_tray, daemon=True).start()
        
        for acc in config.get('accounts', []):
            asyncio.run_coroutine_threadsafe(account_worker(acc), loop)
            print(f"  📱 {acc.get('phone')}")
        
        print(f"\n🌐 http://127.0.0.1:{WEB_PORT}")
        print("🧩 Приложение можно свернуть в системный трей")
        webbrowser.open(f'http://127.0.0.1:{WEB_PORT}')
        
        app.run(host='127.0.0.1', port=WEB_PORT, debug=False, use_reloader=False)
    else:
        print("\n⚠️ Первый запуск!")
        print(f"🌐 http://127.0.0.1:{WEB_PORT}")
        
        config = {'accounts': [], 'message': '', 'min_members': 0}
        
        threading.Thread(target=lambda: (asyncio.set_event_loop(loop), loop.run_forever()), daemon=True).start()
        threading.Thread(target=start_tray, daemon=True).start()
        
        print("🧩 После запуска доступно управление через системный трей")
        webbrowser.open(f'http://127.0.0.1:{WEB_PORT}')
        app.run(host='127.0.0.1', port=WEB_PORT, debug=False, use_reloader=False)
