"""Notificacion nativa de Windows (toast) sin instalar nada, via PowerShell.

El texto se escapa para XML y para la cadena de PowerShell, y el script se pasa
codificado (-EncodedCommand), asi que un titular de noticia no puede inyectar comandos.
"""
import base64
import subprocess
import sys
from xml.sax.saxutils import escape

_APP_ID = r"{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe"


def _ps_literal(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def toast(title: str, body: str) -> bool:
    if sys.platform != "win32":
        print(f"[ALERTA] {title}: {body}")
        return False
    xml = (f'<toast><visual><binding template="ToastGeneric"><text>{escape(title[:80])}</text>'
           f'<text>{escape(body[:200])}</text></binding></visual></toast>')
    script = f"""
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null
$x = New-Object Windows.Data.Xml.Dom.XmlDocument
$x.LoadXml({_ps_literal(xml)})
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier({_ps_literal(_APP_ID)}).Show([Windows.UI.Notifications.ToastNotification]::new($x))
"""
    enc = base64.b64encode(script.encode("utf-16-le")).decode()
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", enc],
                           capture_output=True, timeout=20)
        return r.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        print(f"[ALERTA] {title}: {body}")
        return False
