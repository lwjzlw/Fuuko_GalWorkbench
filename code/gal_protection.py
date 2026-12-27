"""Local, on-demand view of Gal events. Never touch the detected resources."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import threading
import time

# No client inputs go to PowerShell. Discard non-Gal paths, usernames, process
# paths and message bodies in the child before returning any data to the app.
_QUERY = r"""
$ErrorActionPreference='Stop'
[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
$channel='Microsoft-Windows-Windows Defender/Operational'
$old=Get-WinEvent -LogName $channel -Oldest -MaxEvents 1
try {
  $events=Get-WinEvent -FilterHashtable @{LogName=$channel;Id=1006,1007,1008,1009,1010,1011,1012,1116,1117,1118,1119}
} catch {
  if ($_.FullyQualifiedErrorId -notlike 'NoMatchingEventsFound*') {throw}
  $events=@()
}
$pattern='(?i)\\(?:Gal|GalWorkbench|Galgame|LunaTranslator|GARbro|Textractor|Locale[ .]?Emulator|whitecloud|SiglusExtract|crass)\\|\\(?:SiglusExtract|Textractor|LunaTranslator|GARbro)\.exe(?:$|[; ])'
$rows=foreach ($evt in $events) {
  $xml=[xml]$evt.ToXml()
  $f=@{}
  foreach ($part in $xml.Event.EventData.Data) {$f[[string]$part.Name]=$part.'#text'}
  foreach ($location in ([string]$f['Path'] -split ';\s*(?=[\w]+:_)')) {
    if ($location -notmatch $pattern) {continue}
    [pscustomobject]@{
      recorded=$evt.TimeCreated.ToString('o'); record=[long]$evt.RecordId; event=[int]$evt.Id
      name=$f['Threat Name']; detection=$f['Detection ID']; path=($location -replace '^\w+:_','')
      action=$f['Action Name']; action_id=$f['Action ID']; error=$f['Error Code']
    }
  }
}
[pscustomobject]@{checked=(Get-Date).ToString('o'); since=$old.TimeCreated.ToString('o'); events=@($rows)}|ConvertTo-Json -Depth 4 -Compress
"""

_labels = {1006:'检测', 1116:'检测', 1008:'处置失败', 1118:'处置失败', 1119:'处置异常',
           1009:'已记录恢复', 1010:'恢复失败', 1011:'已记录移除', 1012:'移除失败'}
_lock = threading.Lock()
_cached = None
_last = 0.0


def summarize(data):
    rows = {}
    for event in sorted(data['events'], key=lambda e: e['record'], reverse=True):
        key = event['path'].casefold(), event.get('detection') or event.get('name')
        if key not in rows:
            code = event['event']
            if code in (1007, 1117):
                if not re.fullmatch(r'(?:0x)?0+', str(event.get('error')), re.I):
                    label = '处置结果待核实'
                elif str(event.get('action_id')) == '2':
                    label = '曾隔离'
                else:
                    label = event.get('action') or '已处置'
            else:
                label = _labels.get(code, '需复核')
            rows[key] = dict(event, label=label, records=[])
        rows[key]['records'].append(event['record'])
    return dict(checked=data['checked'], since=data['since'], items=list(rows.values()),
                event_count=len(data['events']), inventory_verified=False,
                note='仅显示系统保留的 Gal 相关事件。历史处置不能证明文件仍在隔离区，也不能确认误报。')


def report():
    global _cached, _last
    if os.name != 'nt':
        raise ValueError('仅 Windows 可读取 Defender 事件。')
    with _lock:
        if _cached is not None and time.monotonic() - _last < 15:
            return _cached
        shell = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
        try:
            proc = subprocess.run([str(shell), '-NoProfile', '-NonInteractive', '-Command', _QUERY],
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True,
                                  timeout=15, creationflags=subprocess.CREATE_NO_WINDOW)
            _cached = summarize(json.loads(proc.stdout.decode('utf-8-sig')))
        except (OSError, subprocess.SubprocessError, KeyError, TypeError, ValueError):
            raise ValueError('无法读取 Defender 事件。请检查本机日志与账户权限。') from None
        _last = time.monotonic()
        return _cached
