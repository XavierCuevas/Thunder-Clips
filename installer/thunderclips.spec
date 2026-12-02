# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

block_cipher = None

root_dir = Path.cwd()

datas = [
    (str(root_dir / 'version.json'), '.'),
]

yunet_model = root_dir / 'face_detection_yunet_2023mar.onnx'
if yunet_model.exists():
    datas.append((str(yunet_model), '.'))

# Incluir assets de faster_whisper (incluye silero_vad_v6.onnx para VAD), streamlink plugins y certificados SSL
datas += collect_data_files('faster_whisper')
datas += collect_data_files('certifi')
datas += collect_data_files('streamlink')
datas += collect_data_files('curl_cffi')

hiddenimports = [
    'cryptography',
    'cryptography.hazmat.primitives.asymmetric.ed25519',
    'cryptography.hazmat.primitives.serialization',
    'webview',
    'webview.platforms.edgechromium',
    'webview.platforms.winforms',
    'clr',
    'pythonnet',
    'pystray',
    'PIL',
    'PIL.Image',
    'customtkinter',
    'tkinterdnd2',
    'yt_dlp',
    'streamlink',
    'curl_cffi',
    *collect_submodules('streamlink'),
    'faster_whisper',
    'ctranslate2',
    'onnxruntime',
    'huggingface_hub',
    'tokenizers',
    'dotenv',
    'ffmpeg',
    'cv2',
    'numpy',
    'google.auth',
    'google.oauth2',
    'google_auth_oauthlib',
    'googleapiclient',
    'googleapiclient.discovery',
    'googleapiclient.http',
    'analyzer',
    'audio_energy',
    'config',
    'correccion',
    'diccionarios',
    'discord_bot',
    'downloader',
    'editor',
    'gasto',
    'hardware',
    'library',
    'live_stream_manager',
    'manual_live_dvr',
    'main',
    'meta',
    'publisher',
    'storage_manager',
    'transcriber',
    'updater',
    'vision_analyzer',
    'security',
    'security.crypto',
    'security.fingerprint',
    'security.guards',
    'security.manager',
    'security.sentinel',
    'security.supabase_auth',
    'security.mailer',
    'security.net_guard',
    'security.validator',
    'requests',
    'urllib3',
    'smtplib',
    'email',
    'email.mime.text',
    'email.mime.multipart',
]

a = Analysis(
    [str(root_dir / 'web_app.py')],
    pathex=[str(root_dir)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        'tkinter.test',
        'unittest',
        'matplotlib',
        'n8n_workflow.json',
        'tools',
        'tools.admin_panel',
        'tools.keygen_admin',
        'tools.keygen_admin_gui',
    ],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='ThunderClips',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(root_dir / 'assets' / 'icon.ico'),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='ThunderClips',
)
