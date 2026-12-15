#!/usr/bin/env python3
"""Laudo MekLaudo de GPU AMD no Ubuntu (amdgpu).

Coleta só o que o sistema expõe. Sensor, ferramenta ou arquivo ausente vira
"não disponível" — o HTML não completa buraco com número de exemplo.

Critérios (estresse, não a leitura em repouso):
  delta junction−edge  ≤18 °C aprovado; até 25 °C atenção; acima reprovado
  junction             ≤92 °C aprovado; 93–104 °C atenção; ≥105 °C reprovado
  VRAM                 0 erros no memtest_vulkan aprovado; qualquer erro reprovado
  log amdgpu           ring timeout ou GPU reset no boot atual reprova
  corte                junction ≥105 °C por 5 amostras de 1 Hz encerra o estresse
"""

from __future__ import annotations

import argparse
import csv
import glob
import gzip
import getpass
import ipaddress
import hashlib
import html
import io
import json
import os
import platform
import re
import shutil
import signal
import stat
import struct
import subprocess
import sys
import tarfile
import tempfile
import time
from datetime import datetime, timezone
from copy import deepcopy

import laudo_seguranca as seg

NA = "não disponível"
NAO_INFORMADO = "não informado"
FIRMWARE_NOTA = (
    "Versão do firmware lida da placa. Firmware modificado para mineração costuma trocar essa versão; "
    "compare com a versão de fábrica do modelo no site do fabricante."
)
TOOL = "MekLaudo gerar_laudo_gpu.py"
PREVIEW_MARK = "prévia com dados históricos"

STATUS_PT = {
    "aprovado": "aprovado",
    "atencao": "atenção",
    "reprovado": "reprovado",
    "inconclusivo": "inconclusivo",
    "nao_disponivel": NA,
}


def _stdout_utf8():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def esc(value):
    return html.escape("" if value is None else str(value), quote=True)


def show(value, suffix="", digits=None):
    if value is None or value == "":
        return NA
    if isinstance(value, bool):
        return "sim" if value else "não"
    if isinstance(value, float):
        if digits is None:
            digits = 1
        text = f"{value:.{digits}f}"
    else:
        text = str(value)
    if suffix:
        return f"{text} {suffix}"
    return text


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def read_sysfs(path, default=""):
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            return f.read().strip()
    except Exception:
        return default


def read_int(path):
    raw = read_sysfs(path)
    if raw is None or raw == "":
        return None
    try:
        return int(raw, 0) if raw.lower().startswith("0x") else int(float(raw))
    except ValueError:
        return None


def which(name):
    return shutil.which(name)


def run_text(cmd, timeout=20, env=None):
    try:
        out = subprocess.check_output(
            cmd, text=True, stderr=subprocess.STDOUT, timeout=timeout, errors="replace", env=env
        )
        return out, True
    except Exception as exc:
        return f"{exc}", False


# --- classificação (pura, testável sem GPU) ---------------------------------


def classificar_delta(delta):
    if delta is None:
        return "nao_disponivel"
    if delta <= 18:
        return "aprovado"
    if delta <= 25:
        return "atencao"
    return "reprovado"


def classificar_junction(junction, limite=92, corte=105):
    if junction is None:
        return "nao_disponivel"
    if junction >= corte:
        return "reprovado"
    if junction <= limite:
        return "aprovado"
    if junction < corte:
        return "atencao"
    return "reprovado"


def classificar_vram(errors, executado, dispositivo_gpu, codigo=0, passou=True):
    if not executado or not dispositivo_gpu or errors is None:
        return "nao_disponivel"
    if errors > 0:
        return "reprovado"
    if not passou or not seg.codigo_memtest_limpa(codigo):
        return "nao_disponivel"
    if errors == 0:
        return "aprovado"
    return "nao_disponivel"


def classificar_log(readable, ring_timeout, gpu_reset, incompleto=False):
    if (ring_timeout or 0) > 0 or (gpu_reset or 0) > 0:
        return "reprovado"
    if not readable or incompleto or ring_timeout is None or gpu_reset is None:
        return "nao_disponivel"
    return "aprovado"


def classificar_geral(criterios, corte_seguranca):
    if corte_seguranca:
        return "reprovado"
    estados = [c["status"] for c in criterios]
    if any(s == "reprovado" for s in estados):
        return "reprovado"
    if any(s == "nao_disponivel" for s in estados):
        return "inconclusivo"
    if any(s == "atencao" for s in estados):
        return "atencao"
    if estados and all(s == "aprovado" for s in estados):
        return "aprovado"
    return "inconclusivo"


def _self_check():
    assert classificar_delta(18) == "aprovado"
    assert classificar_delta(18.0) == "aprovado"
    assert classificar_delta(18.1) == "atencao"
    assert classificar_delta(25) == "atencao"
    assert classificar_delta(25.1) == "reprovado"
    assert classificar_delta(None) == "nao_disponivel"
    assert classificar_junction(92) == "aprovado"
    assert classificar_junction(92.1) == "atencao"
    assert classificar_junction(104.9) == "atencao"
    assert classificar_junction(105) == "reprovado"
    assert classificar_junction(None) == "nao_disponivel"
    assert classificar_vram(0, True, True) == "aprovado"
    assert classificar_vram(1, True, True) == "reprovado"
    assert classificar_vram(0, True, False) == "nao_disponivel"
    assert classificar_vram(0, False, True) == "nao_disponivel"
    assert classificar_vram(None, True, True) == "nao_disponivel"
    assert classificar_log(True, 0, 0) == "aprovado"
    assert classificar_log(True, 1, 0) == "reprovado"
    assert classificar_log(True, 0, 2) == "reprovado"
    assert classificar_log(False, 0, 0) == "nao_disponivel"
    assert classificar_log(True, None, 0) == "nao_disponivel"
    base = [
        {"status": "aprovado"},
        {"status": "aprovado"},
        {"status": "aprovado"},
        {"status": "aprovado"},
    ]
    assert classificar_geral(base, False) == "aprovado"
    atencao = deepcopy(base)
    atencao[0]["status"] = "atencao"
    assert classificar_geral(atencao, False) == "atencao"
    falta = deepcopy(base)
    falta[2]["status"] = "nao_disponivel"
    assert classificar_geral(falta, False) == "inconclusivo"
    ruim = deepcopy(base)
    ruim[3]["status"] = "reprovado"
    assert classificar_geral(ruim, False) == "reprovado"
    assert classificar_geral(base, True) == "reprovado"
    print("[OK] critérios de delta, junction, VRAM, log e veredito")


# --- coleta Linux ------------------------------------------------------------


def descrever_placa(dev_path):
    vendor = read_sysfs(os.path.join(dev_path, "vendor")) or None
    device = read_sysfs(os.path.join(dev_path, "device")) or None
    driver = None
    try:
        driver = os.path.basename(os.readlink(os.path.join(dev_path, "driver")))
    except OSError:
        driver = None
    bdf = os.path.basename(os.path.realpath(dev_path))
    return {
        "vendor_id": vendor,
        "device_id": device,
        "driver": driver,
        "pci_bdf": bdf,
        "confirmada": seg.placa_confirmada(vendor, device, driver) and re.fullmatch(r"[0-9a-fA-F]{4}:[0-9a-fA-F]{2}:[0-9a-fA-F]{2}\.[0-7]", bdf) is not None,
    }


def find_amdgpu_card(bdf=None, drm_root="/sys/class/drm"):
    bdf = bdf or os.environ.get("MEKLAUDO_BDF")
    achados = []
    for card_path in sorted(glob.glob(os.path.join(drm_root, "card[0-9]*"))):
        if "-" in os.path.basename(card_path):
            continue
        dev_path = os.path.join(card_path, "device")
        info = descrever_placa(dev_path)
        info["card_path"] = card_path
        info["dev_path"] = dev_path
        if bdf and info["pci_bdf"].lower() == bdf.lower() and info["vendor_id"] != "0x1002":
            raise RuntimeError("NVIDIA/Intel ainda não são suportadas: " + bdf)
        if info["vendor_id"] == "0x1002":
            achados.append(info)
    confirmadas = [c for c in achados if c["confirmada"]]
    if bdf:
        confirmadas = [c for c in confirmadas if c["pci_bdf"].lower() == bdf.lower()]
    if len(confirmadas) == 1 and (bdf or len(achados) == 1):
        return confirmadas[0]
    if not achados:
        raise RuntimeError(
            "NVIDIA/Intel ainda não são suportadas. Não achei GPU AMD em /sys/class/drm. "
            "A carga não começa e nenhuma outra placa entra no lugar."
        )
    raise RuntimeError(
        "A carga não começa: selecione uma única AMD com driver amdgpu usando --bdf DOMÍNIO:BUS:DEV.FUNÇÃO. "
        + "; ".join(
            f"{c['pci_bdf']} vendor={c['vendor_id']} device={c['device_id']} driver={c['driver']}"
            for c in achados
        )
    )


def _hwmon_dir(dev_path):
    for hwmon in sorted(glob.glob(os.path.join(dev_path, "hwmon", "hwmon*"))):
        if read_sysfs(os.path.join(hwmon, "name")) == "amdgpu":
            return hwmon
    return None


def limites_placa(dev_path):
    hwmon = _hwmon_dir(dev_path)
    limites = {"junction_aprovacao_c": 92, "junction_corte_c": 105,
               "junction_fonte": "critério conservador do laudo (92 °C; corte 105 °C)",
               "power_cap_default_w": None, "power_cap_max_w": None, "power_estado": "sem referência",
               "power_cap_w": None, "power_fonte": "não disponível"}
    if not hwmon:
        return limites
    limites["power_cap_w"] = _scaled(hwmon, "power1_cap", 1e-6)
    if seg.numero_finito(limites["power_cap_w"]) and limites["power_cap_w"] > 0:
        limites["power_fonte"] = os.path.join(hwmon, "power1_cap")
    else:
        limites["power_cap_w"] = None
    limites["power_cap_default_w"] = _scaled(hwmon, "power1_cap_default", 1e-6)
    limites["power_cap_max_w"] = _scaled(hwmon, "power1_cap_max", 1e-6)
    atual, padrao = limites["power_cap_w"], limites["power_cap_default_w"]
    if all(seg.numero_finito(v) and v > 0 for v in (atual, padrao)):
        limites["power_estado"] = "reduzido" if atual < padrao else "padrão ou maior"
    sensores = []
    for nome in ("temp2_crit", "temp2_emergency"):
        valor = _scaled(hwmon, nome, 0.001)
        if seg.numero_finito(valor) and valor > 0:
            sensores.append((valor, os.path.join(hwmon, nome)))
    if sensores:
        teto = min(v for v, _ in sensores)
        limites["junction_aprovacao_c"] = min(92, teto)
        limites["junction_corte_c"] = min(105, teto)
        limites["junction_fonte"] = "; ".join(f"{p} = {v} °C" for v, p in sensores) + "; limitado aos critérios conservadores 92/105 °C"
    return limites


def _scaled(hwmon, name, scale):
    raw = read_sysfs(os.path.join(hwmon, name))
    if raw == "" or raw is None:
        return None
    try:
        return round(float(raw) * scale, 2)
    except ValueError:
        return None


def read_temps_hwmon(dev_path):
    """edge / junction / mem só entram com rótulo do kernel. Sem rótulo, o valor
    fica na lista bruta e o campo nomeado continua ausente."""
    hwmon = _hwmon_dir(dev_path)
    out = {
        "temp_edge_c": None,
        "temp_junction_c": None,
        "temp_mem_c": None,
        "temps_brutas": [],
        "fonte": None,
    }
    if not hwmon:
        return out
    out["fonte"] = hwmon
    for path in sorted(glob.glob(os.path.join(hwmon, "temp*_input"))):
        base = os.path.basename(path).replace("_input", "")
        label = read_sysfs(os.path.join(hwmon, base + "_label"))
        value = _scaled(hwmon, base + "_input", 0.001)
        crit = _scaled(hwmon, base + "_crit", 0.001)
        item = {"canal": base, "rotulo": label or None, "c": value, "crit_c": crit}
        out["temps_brutas"].append(item)
        key = (label or "").lower()
        if value is None or not key:
            continue
        if "edge" in key:
            out["temp_edge_c"] = value
        elif "junction" in key or "hotspot" in key:
            out["temp_junction_c"] = value
        elif "mem" in key:
            out["temp_mem_c"] = value
    return out


def read_power_fan(dev_path):
    hwmon = _hwmon_dir(dev_path)
    if not hwmon:
        return {
            "power_avg_w": None,
            "power_cap_w": None,
            "power_cap_default_w": None,
            "power_cap_max_w": None,
            "fan_rpm": None,
            "fan_pwm": None,
            "pwm_max": None,
        }
    power = _scaled(hwmon, "power1_average", 1e-6)
    if power is None:
        power = _scaled(hwmon, "power1_input", 1e-6)
    return {
        "power_avg_w": power,
        "power_cap_w": _scaled(hwmon, "power1_cap", 1e-6),
        "power_cap_default_w": _scaled(hwmon, "power1_cap_default", 1e-6),
        "power_cap_max_w": _scaled(hwmon, "power1_cap_max", 1e-6),
        "fan_rpm": _scaled(hwmon, "fan1_input", 1.0),
        "fan_pwm": _scaled(hwmon, "pwm1", 1.0),
        "pwm_max": _scaled(hwmon, "pwm1_max", 1.0),
    }


def parse_pp_dpm(text):
    rows = []
    if not text:
        return rows
    for line in text.splitlines():
        m = re.search(r"(\d+)\s*:\s*([0-9.]+)\s*MHz(\s*\*)?", line, re.I)
        if not m:
            continue
        rows.append({
            "nivel": int(m.group(1)),
            "mhz": float(m.group(2)),
            "ativo": bool(m.group(3)),
        })
    return rows


def active_mhz(rows):
    for row in rows:
        if row.get("ativo"):
            return row.get("mhz")
    return None


def read_clocks(dev_path):
    sclk = parse_pp_dpm(read_sysfs(os.path.join(dev_path, "pp_dpm_sclk")))
    mclk = parse_pp_dpm(read_sysfs(os.path.join(dev_path, "pp_dpm_mclk")))
    hwmon = _hwmon_dir(dev_path)
    sclk_hw = _scaled(hwmon, "freq1_input", 1e-6) if hwmon else None
    mclk_hw = _scaled(hwmon, "freq2_input", 1e-6) if hwmon else None
    return {
        "pp_dpm_sclk": sclk,
        "pp_dpm_mclk": mclk,
        "sclk_mhz": active_mhz(sclk),
        "mclk_mhz": active_mhz(mclk),
        "sclk_hwmon_mhz": sclk_hw,
        "mclk_hwmon_mhz": mclk_hw,
    }


def _id_sysfs(dev_path, name):
    raw = read_sysfs(os.path.join(dev_path, name))
    if raw and raw not in {"0", "0x0", "(null)"}:
        return raw
    return None


def read_serial(dev_path, lspci=""):
    """O unique_id do driver não é o serial impresso na etiqueta."""
    serial = _id_sysfs(dev_path, "serial_number")
    if not serial:
        board = read_sysfs(os.path.join(dev_path, "board_info")) or ""
        match = re.search(r"^\s*(?:serial_number|serial number|serial)\s*:\s*(\S+)\s*$", board, re.I | re.M)
        if match and match.group(1) not in {"0", "0x0", "(null)"}:
            serial = match.group(1)
    if not serial:
        match = re.search(r"Device Serial Number\s+([0-9a-fA-F-]+)\b", lspci)
        if match and match.group(1).replace("-", "").strip("0"):
            serial = match.group(1)
    return serial, _id_sysfs(dev_path, "unique_id")


def parse_link_lspci(text):
    cap = re.search(
        r"LnkCap:.*?Speed\s+([0-9.]+GT/s).*?Width\s+x(\d+)", text or "", re.S | re.I
    )
    sta = re.search(
        r"LnkSta:.*?Speed\s+([0-9.]+GT/s).*?Width\s+x(\d+)", text or "", re.S | re.I
    )
    return {
        "max_speed": (cap.group(1) + " PCIe") if cap else None,
        "max_width": cap.group(2) if cap else None,
        "cur_speed": (sta.group(1) + " PCIe") if sta else None,
        "cur_width": sta.group(2) if sta else None,
    }


def read_identity(card_path, dev_path):
    bdf = os.path.basename(os.path.realpath(dev_path))
    pci_short = bdf
    lspci, lspci_ok = run_text(["lspci", "-vv", "-s", pci_short], timeout=15)
    parsed = parse_link_lspci(lspci if lspci_ok else "")
    model = None
    subsystem = None
    if lspci_ok:
        for line in lspci.splitlines():
            if re.search(r"VGA compatible controller|Display controller|3D controller", line):
                model = re.split(r"(?:VGA compatible controller|Display controller|3D controller):\s*", line, maxsplit=1)[-1].strip()
            elif line.strip().startswith("Subsystem:"):
                subsystem = line.split(":", 1)[-1].strip()
    cur_speed = read_sysfs(os.path.join(dev_path, "current_link_speed")) or parsed["cur_speed"]
    cur_width = read_sysfs(os.path.join(dev_path, "current_link_width")) or parsed["cur_width"]
    max_speed = read_sysfs(os.path.join(dev_path, "max_link_speed")) or parsed["max_speed"]
    max_width = read_sysfs(os.path.join(dev_path, "max_link_width")) or parsed["max_width"]
    serial, unique_id = read_serial(dev_path, lspci if lspci_ok else "")
    placa = descrever_placa(dev_path)
    vram_total = read_int(os.path.join(dev_path, "mem_info_vram_total"))
    vram_used = read_int(os.path.join(dev_path, "mem_info_vram_used"))
    return {
        "pci_bdf": bdf or None,
        "card": os.path.basename(card_path),
        "vendor_id": placa["vendor_id"],
        "device_id": placa["device_id"],
        "driver": placa["driver"],
        "placa_confirmada": placa["confirmada"],
        "revision": read_sysfs(os.path.join(dev_path, "revision")) or None,
        "subsystem_vendor": read_sysfs(os.path.join(dev_path, "subsystem_vendor")) or None,
        "subsystem_device": read_sysfs(os.path.join(dev_path, "subsystem_device")) or None,
        "model": model,
        "subsystem": subsystem,
        "vbios_version": read_sysfs(os.path.join(dev_path, "vbios_version")) or "não lido",
        "firmware_nota": FIRMWARE_NOTA,
        "serial": serial,
        "serial_nota": None if serial else seg.SERIAL_AUSENTE,
        "gpu_unique_id": unique_id,
        "vram_vendor": (read_sysfs(os.path.join(dev_path, "mem_info_vram_vendor")) or None),
        "vram_total_mib": round(vram_total / (1024 * 1024), 1) if vram_total else None,
        "vram_used_mib": round(vram_used / (1024 * 1024), 1) if vram_used is not None else None,
        "link_speed_current": cur_speed or None,
        "link_width_current": cur_width or None,
        "link_speed_max": max_speed or None,
        "link_width_max": max_width or None,
        "lspci_vv_ok": bool(lspci_ok),
    }


def decode_gpu_metrics(dev_path):
    path = os.path.join(dev_path, "gpu_metrics")
    try:
        with open(path, "rb") as f:
            data = f.read()
    except Exception:
        return None
    if len(data) < 22:
        return None
    try:
        sz, fmt, rev = struct.unpack("<HBB", data[:4])
        temps = struct.unpack("<6H", data[4:16])
        acts = struct.unpack("<3H", data[16:22])
    except Exception:
        return None
    return {
        "header": f"v{fmt}.{rev} ({sz} bytes)",
        "temp_edge_c": temps[0],
        "temp_hotspot_c": temps[1],
        "temp_mem_c": temps[2],
        "temp_vrgfx_c": temps[3],
        "temp_vrsoc_c": temps[4],
        "gfx_activity_pct": acts[0],
        "umc_activity_pct": acts[1],
        "mm_activity_pct": acts[2],
    }


def snapshot(dev_path):
    temps = read_temps_hwmon(dev_path)
    power = read_power_fan(dev_path)
    clocks = read_clocks(dev_path)
    row = {
        "temp_edge_c": temps["temp_edge_c"],
        "temp_junction_c": temps["temp_junction_c"],
        "temp_mem_c": temps["temp_mem_c"],
        "power_avg_w": power["power_avg_w"],
        "power_cap_w": power["power_cap_w"],
        "power_cap_default_w": power["power_cap_default_w"],
        "power_cap_max_w": power["power_cap_max_w"],
        "gpu_busy_percent": read_int(os.path.join(dev_path, "gpu_busy_percent")),
        "fan_rpm": power["fan_rpm"],
        "fan_pwm": power["fan_pwm"],
        "sclk_mhz": clocks["sclk_mhz"],
        "mclk_mhz": clocks["mclk_mhz"],
        "sclk_hwmon_mhz": clocks["sclk_hwmon_mhz"],
        "mclk_hwmon_mhz": clocks["mclk_hwmon_mhz"],
    }
    return row, temps, power, clocks


def ler_kernel(since=None):
    cmd = ["journalctl", "-k", "-b", "--no-pager", "-o", "short-iso"]
    if since:
        cmd = cmd + ["--since", since]
    # Vários dias de audit/AppArmor podem exceder 25 s mesmo sem erro de acesso.
    text, ok = run_text(cmd, timeout=120)
    if ok:
        return {"ok": True, "texto": text, "fonte": "journalctl -k -b", "truncado": False, "janela": bool(since)}
    text, ok = run_text(["dmesg", "-T"], timeout=25)
    if ok:
        return {
            "ok": True,
            "texto": text,
            "fonte": "dmesg -T",
            "truncado": True,
        }
    return {"ok": False, "texto": "", "fonte": None, "truncado": True}


def scan_amdgpu_log(bdf, since=None):
    boot = ler_kernel()
    janela = ler_kernel(since) if since else {"ok": True, "texto": "", "fonte": None, "truncado": False}
    return seg.juntar_kernel([boot, janela], bdf)


def _spawn(cmd, log_path, env, cwd=None):
    seg.escrever_exclusivo(log_path, "", texto=True)
    return _spawn_anexo(cmd, log_path, env, cwd=cwd)


def _spawn_anexo(cmd, log_path, env, cwd=None):
    """Abre o log já existente no fim. Não apaga o que a rodada anterior gravou."""
    inicio_log = os.path.getsize(log_path)
    log = open(log_path, "a", encoding="utf-8", newline="\n")
    try:
        kwargs = {
            "stdout": log,
            "stderr": subprocess.STDOUT,
            "stdin": subprocess.DEVNULL,
            "env": env,
        }
        if cwd is not None:
            kwargs["cwd"] = cwd
        if os.name == "nt":
            kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            kwargs["start_new_session"] = True
        proc = subprocess.Popen(cmd, **kwargs)
    except Exception:
        log.close()
        raise
    proc._mek_log = log
    grupo = seg.GrupoProc(proc)
    grupo.inicio_log = inicio_log
    return grupo


def _fechar_log(grupo):
    if grupo is None:
        return
    log = getattr(grupo.proc, "_mek_log", None)
    if log:
        try:
            log.close()
        except Exception:
            pass


def _prefixo(cmd):
    if which("stdbuf"):
        return ["stdbuf", "-oL", "-eL"] + cmd
    return cmd


# O vkmark imprime o placar e sai com código 0 quando a lista acaba.
# Sessenta cenas de 15 s fecham os 900 s sem sobra; a folga segura o processo
# além do prazo, e o gerador continua matando a carga no fim da janela.
FOLGA_CENAS_S = 60


def _repeticoes_de_fatia(duracao_s, fatia):
    alvo = float(duracao_s) + FOLGA_CENAS_S
    return max(1, int((alvo + fatia - 1) // fatia))


def _cenas_curtas(duracao_s, nome):
    """Cenas de 30 s. O registro avança a cada cena, não só no fim da janela inteira."""
    fatia = 30
    repeticoes = _repeticoes_de_fatia(duracao_s, fatia)
    args = []
    for _ in range(repeticoes):
        args += ["-b", f"{nome}:duration={fatia}"]
    return args


CENAS_VKMARK = ("vertex", "texture", "shading", "cube", "clear", "desktop")


def _cenas_vkmark(duracao_s):
    """FPS a cada até 15 s; provas curtas também precisam terminar cenas antes do corte.

    O nome é obrigatório: '-b :duration=30' não limita a cena neste vkmark.
    Cenas repetidas entram de novo: este vkmark não deduplica o -b.
    A soma passa da janela pedida (folga de 60 s).
    Com _prefixo (stdbuf), cada FPS chega ao arquivo ao terminar a cena.
    """
    fatia = max(1, min(15, int(float(duracao_s) / 3)))
    repeticoes = _repeticoes_de_fatia(duracao_s, fatia)
    args = []
    for i in range(repeticoes):
        nome = CENAS_VKMARK[i % len(CENAS_VKMARK)]
        args += ["-b", f"{nome}:duration={fatia}"]
    return args


def _argv_vkmark(winsys, duracao_s, drm_node=None):
    """--run-forever: se a lista acabar, o vkmark volta à primeira cena
    em vez de imprimir o placar e encerrar. O corte continua sendo o nosso."""
    cmd = ["vkmark", "--winsys", winsys, "--run-forever"]
    if winsys == "kms" and drm_node:
        cmd += ["--winsys-options", "kms-drm-device=" + drm_node]
    return cmd + _cenas_vkmark(duracao_s)


def plugin_vkmark(nome):
    pastas = glob.glob("/usr/lib/*/vkmark") + glob.glob("/usr/lib/vkmark")
    return any(os.path.isfile(os.path.join(pasta, nome + ".so")) for pasta in pastas)


def detectar_grafico():
    """x11 ou wayland quando há servidor. Vazio quando a máquina está sem um."""
    if os.environ.get("WAYLAND_DISPLAY"):
        return "wayland"
    if os.environ.get("DISPLAY") or glob.glob("/tmp/.X11-unix/X*"):
        return "x11"
    return ""


def no_dri(dev_path):
    card = os.path.basename(os.path.dirname(dev_path or ""))
    if not card.startswith("card"):
        return None
    node = "/dev/dri/" + card
    if os.path.exists(node):
        return node
    return None


def candidatos_3d(duracao_s, ajuda_vkmark="", drm_ok=False, grafico=None, drm_node=None):
    """Com desktop, só backends que não pedem DRM master. KMS fica para a máquina sem tela."""
    del ajuda_vkmark, drm_ok
    if grafico is None:
        grafico = detectar_grafico()
    lista = []
    if grafico == "x11":
        if which("vkmark") and plugin_vkmark("xcb"):
            lista.append((_argv_vkmark("xcb", duracao_s), "vkmark --winsys xcb"))
        for nome in ("glmark2-x11", "glmark2-es2-x11"):
            if which(nome):
                lista.append(([nome] + _cenas_curtas(duracao_s, "terrain"), nome))
                break
        return lista
    if grafico == "wayland":
        if which("vkmark") and plugin_vkmark("wayland"):
            lista.append((_argv_vkmark("wayland", duracao_s), "vkmark --winsys wayland"))
        for nome in ("glmark2-wayland", "glmark2-es2-wayland"):
            if which(nome):
                lista.append(([nome] + _cenas_curtas(duracao_s, "terrain"), nome))
                break
        return lista
    if which("vkmark") and plugin_vkmark("headless"):
        lista.append((_argv_vkmark("headless", duracao_s), "vkmark --winsys headless"))
    if which("glmark2-drm"):
        lista.append((["glmark2-drm"] + _cenas_curtas(duracao_s, "terrain"), "glmark2-drm"))
    if which("vkmark") and plugin_vkmark("kms"):
        lista.append((_argv_vkmark("kms", duracao_s, drm_node), "vkmark --winsys kms"))
    return lista


def avaliar_sonda_3d(texto, vivo, bdf, device_id=None, nomes_vulkan=()):
    """confirma, rejeita ou espera. llvmpipe e DRM master não seguram o candidato."""
    texto = texto or ""
    if "Failed to become DRM master" in texto or "Failed to find specified window system" in texto:
        return "rejeita"
    if seg.render_eh_software(texto) and (
        "GL_RENDERER" in texto or "Device Name" in texto or "llvmpipe" in texto
    ):
        return "rejeita"
    if vivo and seg.render_confirma_placa(texto, bdf, device_id, nomes_vulkan):
        return "confirma"
    if not vivo:
        return "rejeita"
    return "espera"


def deve_iniciar_memtest(render_confirmado):
    """Sem a placa detectada confirmada no renderizador, o memtest nem começa."""
    return bool(render_confirmado)


def frase_backend(grafico, rotulo):
    if grafico == "x11":
        if rotulo:
            return True, "com o desktop ligado, o backend sem DRM master é " + rotulo
        return False, "com o desktop X11 ligado, falta vkmark --winsys xcb ou glmark2-x11"
    if grafico == "wayland":
        if rotulo:
            return True, "com o desktop Wayland ligado, o backend sem DRM master é " + rotulo
        return False, "com o desktop Wayland ligado, falta vkmark --winsys wayland ou glmark2-wayland"
    if rotulo:
        return True, "sem servidor gráfico, o backend é " + rotulo
    return False, "sem servidor gráfico, falta glmark2-drm ou vkmark com KMS"


def situacao_3d():
    ajuda = ""
    if which("vkmark"):
        texto, ok = run_text(["vkmark", "--help"], timeout=15)
        ajuda = texto if ok else ""
    dri = False
    if os.path.isdir("/dev/dri"):
        for card in glob.glob("/dev/dri/card*"):
            if os.access(card, os.R_OK | os.W_OK):
                dri = True
                break
    conectores = []
    for status in glob.glob("/sys/class/drm/card*-*/status"):
        conectores.append(read_sysfs(status))
    sem_console = not (os.isatty(0) or os.isatty(1))
    return ajuda, dri, conectores, sem_console


def stress_run(dev_path, bdf, duration_s, out_dir, memtest_tar):
    limites = limites_placa(dev_path)
    device_id = read_sysfs(os.path.join(dev_path, "device")) or None
    vazio = {
        "limites": limites,
        "executado": False,
        "motivo": "estresse não executado",
        "motivo_termico": "estresse não executado",
        "ferramenta_3d": None,
        "ferramenta_vram": None,
        "corte_seguranca": False,
        "sensor_abortou": False,
        "duracao_pedida_s": duration_s,
        "duracao_s": 0,
        "sob_carga_s": 0,
        "cobertura": 0,
        "amostras": [],
        "vram_erros": None,
        "vram_dispositivo_gpu": False,
        "vram_passou": False,
        "vram_codigo": None,
        "vram_nota": "memtest_vulkan não executado",
        "render_ok": False,
        "classe_3d": "inconclusivo",
        "carga_termica_ok": False,
        "codigo_3d": None,
        "janela_ok": False,
        "agregados": None,
        "bloqueado": False,
        "travou": False,
        "parada_precoce": False,
    }
    try:
        row, _, _, _ = snapshot(dev_path)
    except Exception as exc:
        vazio["motivo"] = "coleta do sensor falhou antes da carga: " + str(exc)
        vazio["motivo_termico"] = vazio["motivo"]
        vazio["bloqueado"] = True
        return vazio
    pode, motivo = seg.pode_iniciar_carga(row.get("temp_junction_c"), limites["junction_corte_c"])
    if not pode:
        vazio["motivo"] = motivo
        vazio["motivo_termico"] = motivo
        vazio["bloqueado"] = True
        return vazio
    try:
        seg.provar_encerramento()
    except Exception as exc:
        vazio["motivo"] = str(exc) + " — a carga na GPU não começa"
        vazio["motivo_termico"] = vazio["motivo"]
        vazio["bloqueado"] = True
        return vazio
    try:
        row, _, _, _ = snapshot(dev_path)
    except Exception as exc:
        vazio["motivo"] = "coleta do sensor falhou depois do teste de encerramento: " + str(exc)
        vazio["motivo_termico"] = vazio["motivo"]
        vazio["bloqueado"] = True
        return vazio
    pode, motivo = seg.pode_iniciar_carga(row.get("temp_junction_c"), limites["junction_corte_c"])
    if not pode:
        vazio["motivo"] = motivo
        vazio["motivo_termico"] = motivo
        vazio["bloqueado"] = True
        return vazio
    binario = None
    try:
        binario = seg.extrair_memtest(memtest_tar, os.path.join(out_dir, "memtest-privado"))
    except Exception as exc:
        vazio["motivo"] = str(exc)
        vazio["motivo_termico"] = vazio["motivo"]
        vazio["vram_nota"] = str(exc)
        vazio["bloqueado"] = True
        return vazio
    log3 = os.path.join(out_dir, "estresse-3d.log")
    logv = os.path.join(out_dir, "estresse-vram.log")
    env = seg.ambiente_gpu(bdf, device_id)
    # Consulta sem carga. O nome do renderizador será comparado com a identidade PCI.
    info_vk, info_ok = run_text(["vulkaninfo"], timeout=30, env=env)
    nomes_vulkan = seg.nomes_vulkan_confirmados(info_vk if info_ok else "", bdf, device_id)
    seg.escrever_exclusivo(os.path.join(out_dir, "identidade-vulkan.txt"), info_vk, texto=True)
    grupos = []
    ferramenta = None
    grupo_3d = None
    grupo_vram = None
    estado = seg.novo_estado_termico()
    amostras = []
    sob_carga = 0.0
    render_na_sonda = False
    comando_3d = None
    ativo_3d = {"grupo": None}
    try:
        for cmd, rotulo in candidatos_3d(duration_s, grafico=detectar_grafico(), drm_node=no_dri(dev_path)):
            prefixado = _prefixo(cmd)
            try:
                grupo = _spawn(prefixado, log3, env)
            except Exception:
                continue
            grupos.append(grupo)
            sonda_ate = time.monotonic() + 8
            abortar_sonda = None
            veredito = "espera"
            while time.monotonic() < sonda_ate:
                try:
                    amostra, _, _, _ = snapshot(dev_path)
                except Exception as exc:
                    abortar_sonda = "coleta do sensor falhou ao subir a carga: " + str(exc)
                    break
                pode_agora, motivo_agora = seg.pode_iniciar_carga(amostra.get("temp_junction_c"), limites["junction_corte_c"])
                if not pode_agora:
                    abortar_sonda = motivo_agora
                    break
                texto = ""
                if os.path.isfile(log3):
                    texto = open(log3, encoding="utf-8", errors="replace").read()
                veredito = avaliar_sonda_3d(texto, seg.grupo_vivo(grupo), bdf, device_id, nomes_vulkan)
                if veredito != "espera":
                    break
                time.sleep(0.2)
            if abortar_sonda:
                vazio["motivo"] = abortar_sonda
                vazio["motivo_termico"] = abortar_sonda
                vazio["sensor_abortou"] = True
                if seg.numero_finito(amostra.get("temp_junction_c")) and amostra["temp_junction_c"] >= limites["junction_corte_c"]:
                    vazio["corte_seguranca"] = True
                return vazio
            if veredito == "confirma":
                ferramenta = rotulo
                grupo_3d = grupo
                comando_3d = prefixado
                ativo_3d["grupo"] = grupo
                render_na_sonda = True
                break
            seg.encerrar_grupos([grupo])
            _fechar_log(grupo)
            if grupo in grupos:
                grupos.remove(grupo)
            if os.path.isfile(log3):
                os.remove(log3)
        if deve_iniciar_memtest(render_na_sonda):
            try:
                grupo_vram = _spawn(_prefixo([binario]), logv, env, cwd=os.path.dirname(binario))
                grupos.append(grupo_vram)
            except Exception as exc:
                vazio["vram_nota"] = str(exc)
        elif binario:
            vazio["vram_nota"] = "memtest_vulkan não iniciou: a carga 3D não confirmou a placa detectada"
        if not grupos:
            vazio["motivo"] = "nenhuma ferramenta de carga chegou a subir"
            vazio["motivo_termico"] = vazio["motivo"]
            vazio["bloqueado"] = True
            return vazio

        def ler():
            amostra, _, _, _ = snapshot(dev_path)
            amostra["t_iso"] = datetime.now().isoformat(timespec="seconds")
            return amostra

        def medir():
            try:
                return os.path.getsize(log3)
            except OSError:
                return 0

        def religar():
            anterior = ativo_3d["grupo"]
            _fechar_log(anterior)
            novo = _spawn_anexo(comando_3d, log3, env)
            ativo_3d["grupo"] = novo
            return novo

        def validar_rodada(grupo):
            with open(log3, "rb") as handle:
                handle.seek(grupo.inicio_log)
                return re.search(rb"Score\s*[:=]\s*[0-9]+", handle.read(), re.I) is not None

        estado, amostras, sob_carga = seg.vigiar(
            ler,
            grupos,
            duration_s,
            grupo_3d=grupo_3d,
            grupo_vram=grupo_vram,
            medir_progresso=medir if grupo_3d is not None else None,
            religar_3d=religar if comando_3d else None,
            limite_junction=limites["junction_corte_c"],
            validar_rodada=validar_rodada,
        )
    finally:
        try:
            seg.encerrar_grupos(grupos)
        finally:
            for grupo in grupos:
                _fechar_log(grupo)
    codigo_3d = grupo_3d.proc.poll() if grupo_3d is not None else None
    ultimo_3d = ativo_3d["grupo"]
    if ultimo_3d is not None and ultimo_3d is not grupo_3d:
        codigo_ultimo = ultimo_3d.proc.poll()
        if codigo_3d in (0, -2, 130, -15, -9, None):
            codigo_3d = codigo_ultimo
            grupo_3d = ultimo_3d
    codigo_vram = grupo_vram.proc.poll() if grupo_vram is not None else None
    log3_txt = ""
    logv_txt = ""
    if os.path.isfile(log3):
        log3_txt = open(log3, encoding="utf-8", errors="replace").read()
    if os.path.isfile(logv):
        logv_txt = open(logv, encoding="utf-8", errors="replace").read()
    sob_3d = estado.get("sob_3d") or 0
    sob_vram = estado.get("sob_vram") or 0
    marcas = estado.get("marcas_3d") or []
    classe_3d = seg.classificar_janela_3d(duration_s, sob_3d, marcas, codigo_3d, sinais_supervisor=getattr(ultimo_3d, "sinais_supervisor", ()))
    if estado.get("falha_3d"):
        classe_3d = "inconclusivo"
    travou = classe_3d == "reprovado"
    vram = seg.parse_vram_log(
        logv_txt,
        bdf,
        codigo_vram,
        grupo_vram is not None,
        device_id=device_id,
        cobriu_janela=seg.janela_valida(duration_s, sob_vram, 1),
    )
    render_ok = bool(ferramenta) and seg.render_confirma_placa(log3_txt, bdf, device_id, nomes_vulkan)
    cobertura = seg.cobertura_sensores(amostras)
    carga_termica_ok = carga_termica_suficiente(amostras, limites)
    janela_ok = (
        classe_3d == "sustentou"
        and render_ok
        and not estado["abortar"]
        and seg.janela_valida(duration_s, sob_3d, cobertura)
    )
    motivo = None
    if estado["corte"]:
        motivo = estado["motivo"]
    elif estado["abortar"]:
        motivo = estado["motivo"]
    elif travou:
        motivo = "a ferramenta 3D ficou viva sem progredir (travamento)"
    elif not ferramenta:
        motivo = "sem carga 3D que confirme a placa detectada (no desktop, vkmark xcb; sem tela, KMS)"
    elif not render_ok:
        motivo = "o renderizador não confirmou a placa detectada pelo device id / BDF neste BDF"
    elif classe_3d != "sustentou":
        if sob_3d >= seg.JANELA_MIN * duration_s and marcas:
            motivo = "a ferramenta 3D parou de progredir no meio da janela"
        else:
            motivo = (
                f"a ferramenta 3D parou cedo ({sob_3d:.0f} s de {duration_s:.0f} s) "
                "ou o código de saída não fecha"
            )
    elif not janela_ok:
        motivo = (
            f"janela 3D {sob_3d:.0f} s de {duration_s:.0f} s "
            f"(cobertura de sensores {cobertura:.0%}); precisa de 90%"
        )
    elif not carga_termica_ok:
        motivo = (
            "carga térmica insuficiente ou sem medição: precisa de GPU ocupada ≥90% "
            "e potência ≥90% do teto em ≥90% das amostras; temperaturas inconclusivas"
        )
    return {
        "limites": limites,
        "executado": True,
        "motivo": motivo,
        "motivo_termico": motivo,
        "ferramenta_3d": ferramenta,
        "ferramenta_vram": "memtest_vulkan v0.5.0" if binario else None,
        "corte_seguranca": bool(estado["corte"]),
        "sensor_abortou": bool(estado["abortar"]),
        "duracao_pedida_s": duration_s,
        "duracao_s": round(amostras[-1]["t_s"], 2) if amostras else 0,
        "sob_carga_s": round(sob_3d, 2),
        "cobertura": round(cobertura, 3),
        "amostras": amostras,
        "vram_erros": vram["erros"],
        "vram_dispositivo_gpu": vram["dispositivo_ok"],
        "vram_passou": vram["passou"],
        "vram_codigo": vram["codigo_saida"],
        "vram_nota": vram["nota"],
        "render_ok": render_ok,
        "classe_3d": classe_3d,
        "carga_termica_ok": carga_termica_ok,
        "codigo_3d": codigo_3d,
        "rodadas_3d": estado.get("rodadas_3d", []),
        "falha_3d": estado.get("falha_3d", False),
        "janela_ok": janela_ok,
        "bloqueado": False,
        "travou": travou,
        "parada_precoce": bool(ferramenta) and classe_3d == "inconclusivo" and not estado["abortar"],
        "agregados": agregados(amostras),
    }


def carga_termica_suficiente(amostras, limites=None):
    """Congela o teto inicial; sem padrão confiável não aprova a térmica."""
    if not amostras:
        return False
    referencia = limites if limites is not None else amostras[0]
    cap = referencia.get("power_cap_w")
    padrao = referencia.get("power_cap_default_w")
    if not all(seg.numero_finito(v) and v > 0 for v in (cap, padrao)) or cap < padrao:
        return False
    fortes = 0
    for amostra in amostras:
        # Toda mudança de teto invalida a avaliação; nunca acompanha um teto reduzido.
        if amostra.get("power_cap_w") != cap:
            return False
        busy, power = amostra.get("gpu_busy_percent"), amostra.get("power_avg_w")
        if all(seg.numero_finito(v) for v in (busy, power)):
            fortes += 90 <= busy <= 100 and power >= 0.9 * cap
    return fortes / len(amostras) >= 0.9


def agregados(samples):
    def col(key):
        vals = [s.get(key) for s in samples if isinstance(s.get(key), (int, float))]
        if not vals:
            return None, None
        return min(vals), max(vals)

    deltas = []
    for s in samples:
        e, j = s.get("temp_edge_c"), s.get("temp_junction_c")
        if isinstance(e, (int, float)) and isinstance(j, (int, float)):
            deltas.append(j - e)
    jmin, jmax = col("temp_junction_c")
    return {
        "n": len(samples),
        "delta_max_c": round(max(deltas), 2) if deltas else None,
        "junction_max_c": jmax,
        "junction_min_c": jmin,
        "edge_max_c": col("temp_edge_c")[1],
        "mem_max_c": col("temp_mem_c")[1],
        "power_max_w": col("power_avg_w")[1],
        "sclk_max_mhz": col("sclk_mhz")[1],
        "mclk_max_mhz": col("mclk_mhz")[1],
    }


def avaliar(stress, log_info, temperatura_vale):
    """temperatura_vale: True se a janela de carga serve para os critérios térmicos."""
    corte = bool(stress.get("corte_seguranca"))
    if temperatura_vale:
        delta = stress["agregados"]["delta_max_c"]
        junction = stress["agregados"]["junction_max_c"]
        delta_det = f"maior junction−edge na carga: {show(delta, '°C')}"
        j_det = f"maior junction na carga: {show(junction, '°C')}"
    else:
        delta = None
        junction = None
        delta_det = stress.get("motivo_termico") or "estresse térmico não executado"
        j_det = delta_det
    if corte:
        j_status = "reprovado"
        j_det = "corte de segurança: junction no teto por 5 leituras ou 5 s"
    else:
        limites = stress.get("limites") or {}
        j_status = classificar_junction(junction, limites.get("junction_aprovacao_c", 92), limites.get("junction_corte_c", 105))
        j_det += "; limite: " + limites.get("junction_fonte", "critério conservador 92/105 °C")
    criterios = [
        {
            "id": "delta",
            "rotulo": "Delta edge × junction na carga",
            "status": classificar_delta(delta),
            "detalhe": delta_det,
        },
        {
            "id": "junction",
            "rotulo": "Junction na carga (teto registrado)",
            "status": j_status,
            "detalhe": j_det,
        },
        {
            "id": "vram",
            "rotulo": "Erros de VRAM (memtest_vulkan)",
            "status": classificar_vram(
                stress.get("vram_erros"),
                bool(stress.get("ferramenta_vram")),
                bool(stress.get("vram_dispositivo_gpu")),
                stress.get("vram_codigo"),
                bool(stress.get("vram_passou")),
            ),
            "detalhe": stress.get("vram_nota") or NA,
        },
        {
            "id": "amdgpu_log",
            "rotulo": "Log amdgpu do boot (ring timeout, GPU reset)",
            "status": classificar_log(
                log_info.get("readable"),
                log_info.get("ring_timeout"),
                log_info.get("gpu_reset"),
                bool(log_info.get("incompleto")),
            ),
            "detalhe": (
                f"ring timeout {log_info.get('ring_timeout')}, "
                f"GPU reset {log_info.get('gpu_reset')} ({log_info.get('fonte')})"
                if log_info.get("readable")
                else (log_info.get("erro") or NA)
            ),
        },
    ]
    geral = classificar_geral(criterios, corte)
    if stress.get("travou"):
        geral = "reprovado"
    return {
        "geral": geral,
        "corte_seguranca": corte,
        "criterios": criterios,
    }


def empty_stress():
    return {
        "executado": False,
        "motivo": "estresse não executado",
        "motivo_termico": "estresse não executado",
        "ferramenta_3d": None,
        "ferramenta_vram": None,
        "corte_seguranca": False,
        "sensor_abortou": False,
        "duracao_pedida_s": None,
        "duracao_s": 0,
        "sob_carga_s": 0,
        "cobertura": 0,
        "amostras": [],
        "vram_erros": None,
        "vram_dispositivo_gpu": False,
        "vram_passou": False,
        "vram_codigo": None,
        "vram_nota": "memtest_vulkan não executado",
        "render_ok": False,
        "classe_3d": "inconclusivo",
        "carga_termica_ok": False,
        "codigo_3d": None,
        "janela_ok": False,
        "bloqueado": False,
        "travou": False,
        "parada_precoce": False,
        "agregados": agregados([]),
    }


# --- procedência e fotos ----------------------------------------------------


PROV_KEYS = (
    "data_compra",
    "loja",
    "preco_pago_brl",
    "nota_fiscal_presente",
    "nota_fiscal_arquivo",
    "caixa_presente",
    "acessorios",
    "horas_uso_aprox",
    "mineracao",
    "observacao",
)


def empty_provenance():
    return {k: None for k in PROV_KEYS}


def load_provenance(path):
    data = empty_provenance()
    if not path:
        return data, None
    with open(path, "r", encoding="utf-8") as f:
        raw = json.load(f)
    if not isinstance(raw, dict):
        raise RuntimeError("procedência precisa ser um objeto JSON")
    for key in PROV_KEYS:
        if key in raw:
            data[key] = raw[key]
    arquivo = data.get("nota_fiscal_arquivo")
    data["nota_fiscal_sha256"] = None
    if arquivo:
        if not seg.arquivo_regular(arquivo):
            raise SystemExit("A nota fiscal precisa ser um arquivo PDF regular, não um link.")
        if not str(arquivo).lower().endswith(".pdf"):
            raise SystemExit("A nota fiscal precisa ser um PDF.")
        digest, bruto = seg.sha256_arquivo(arquivo)
        if not bruto.startswith(b"%PDF-"):
            raise SystemExit(
                "A nota fiscal não começa com %PDF-. O hash só entra para esses bytes."
            )
        data["nota_fiscal_sha256"] = digest
    for chave in ("nota_fiscal_presente", "caixa_presente", "mineracao"):
        valor = data.get(chave)
        if valor is not None and not isinstance(valor, bool):
            raise SystemExit(chave + " precisa ser true, false ou null.")
    return data, os.path.abspath(path)


def origem_declarada(value):
    if value is None or value == "":
        return NA, "ausente"
    return value, "declarado pelo vendedor"


FOTO_PAPEIS = ("frente", "verso", "serial", "caixa", "nota")


def collect_photos(folder):
    fotos = []
    if not folder:
        return fotos
    if os.path.islink(folder) or not os.path.isdir(folder):
        raise SystemExit("A pasta de fotos precisa ser um diretório de verdade, não um link.")
    for papel in FOTO_PAPEIS:
        matches = []
        for ext in (".jpg", ".jpeg", ".png"):
            candidato = os.path.join(folder, papel + ext)
            if os.path.lexists(candidato):
                matches.append(candidato)
        if not matches:
            continue
        src = matches[0]
        if not seg.arquivo_regular(src):
            raise SystemExit("A foto " + papel + " precisa ser um arquivo regular, não um link.")
        bruto = seg.ler_regular(src)
        if seg.tipo_imagem(bruto) is None:
            raise SystemExit("A foto " + papel + " não é JPEG nem PNG.")
        fotos.append({
            "papel": papel,
            "origem": os.path.abspath(src),
            "nome": papel + (".jpg" if bruto.startswith(b"\xff\xd8") else ".png"),
            "sha256": hashlib.sha256(bruto).hexdigest(),
            "bytes": len(bruto),
            "bruto": bruto,
        })
    return fotos


def copy_photos(fotos, out_dir):
    dest_dir = os.path.join(out_dir, "fotos")
    if fotos:
        seg.criar_pasta_privada(dest_dir) if not os.path.exists(dest_dir) else None
        if os.path.islink(dest_dir):
            raise SystemExit("fotos/ é um link")
        if not os.path.isdir(dest_dir):
            seg.criar_pasta_privada(dest_dir)
    for foto in fotos:
        dest = os.path.join(dest_dir, foto["nome"])
        seg.escrever_exclusivo(dest, foto["bruto"], texto=False)
        foto["arquivo"] = "fotos/" + foto["nome"]
        if foto["papel"] in seg.FOTOS_PUBLICAS:
            foto["publico"] = seg.imagem_publica(foto["bruto"])


# --- prévia a partir do JSON de 10/11 ---------------------------------------


def _num(value):
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return value
    return None


def import_legacy(path):
    with open(path, "r", encoding="utf-8") as f:
        old = json.load(f)
    g = old.get("gpu_info") or {}
    h = old.get("hwmon") or {}
    meta = old.get("report_metadata") or {}
    model = g.get("model") or None
    subsystem = g.get("subsystem") or None
    vend = dev = None
    sub_v = sub_d = None
    m_id = re.search(r"\[([0-9A-Fa-f]{4}):([0-9A-Fa-f]{4})\]", model or "")
    if m_id:
        vend, dev = "0x" + m_id.group(1).lower(), "0x" + m_id.group(2).lower()
    s_id = re.search(r"\[([0-9A-Fa-f]{4}):([0-9A-Fa-f]{4})\]", subsystem or "")
    if s_id:
        sub_v, sub_d = "0x" + s_id.group(1).lower(), "0x" + s_id.group(2).lower()
    leitura = {
        "temp_edge_c": _num(h.get("temp_edge_c")),
        "temp_junction_c": _num(h.get("temp_junction_c")),
        "temp_mem_c": _num(h.get("temp_mem_c")),
        "power_avg_w": _num(h.get("power_avg_w")),
        "power_cap_w": _num(h.get("power_cap_w")),
        "fan_rpm": _num(h.get("fan_rpm")),
        "fan_pwm": _num(h.get("fan_pwm")),
        "sclk_hwmon_mhz": _num(h.get("sclk_mhz")),
        "mclk_hwmon_mhz": _num(h.get("mclk_mhz")),
        "vddgfx_mv": _num(h.get("vddgfx_mv")),
        "nota": (
            "Uma leitura histórica de repouso. "
            "O protótipo chamou temp1/temp2/temp3 de edge/junction/mem. "
            "Esta prévia não relê o hwmon."
        ),
    }
    ident = {
        "pci_bdf": g.get("pci_bdf") or None,
        "card": None,
        "vendor_id": g.get("vendor_id") or vend,
        "device_id": g.get("device_id") or dev,
        "revision": g.get("revision") or None,
        "subsystem_vendor": sub_v,
        "subsystem_device": sub_d,
        "model": model,
        "subsystem": subsystem,
        "vbios_version": g.get("vbios_version") or None,
        "driver": None,
        "placa_confirmada": False,
        "serial": None,
        "gpu_unique_id": None,
        "vram_vendor": g.get("vram_vendor") or None,
        "vram_total_mib": _num(g.get("vram_total_mib")),
        "vram_used_mib": _num(g.get("vram_used_mib")),
        "link_speed_current": g.get("current_link_speed") or None,
        "link_width_current": g.get("current_link_width") or None,
        "link_speed_max": None,
        "link_width_max": None,
        "lspci_vv_ok": False,
    }
    clocks = {
        "pp_dpm_sclk": [],
        "pp_dpm_mclk": [],
        "sclk_mhz": None,
        "mclk_mhz": None,
        "sclk_hwmon_mhz": leitura["sclk_hwmon_mhz"],
        "mclk_hwmon_mhz": leitura["mclk_hwmon_mhz"],
    }
    stress = empty_stress()
    stress["motivo"] = "prévia histórica: o estresse não foi medido"
    stress["motivo_termico"] = stress["motivo"]
    stress["vram_nota"] = "memtest_vulkan não faz parte da evidência histórica"
    log_info = {
        "readable": False,
        "fonte": None,
        "ring_timeout": None,
        "gpu_reset": None,
        "linhas": [],
        "incompleto": True,
        "erro": "dmesg/journal não foi gravado na evidência histórica",
    }
    ex = old.get("extrapolated_lifecycle") or {}
    contexto = {
        "medido_em": meta.get("generated_at"),
        "os_kernel": meta.get("os_kernel"),
        "host_lifecycle": old.get("host_lifecycle"),
        "session_comparison": old.get("session_comparison"),
        "sysstat_daily_cpu": old.get("sysstat_daily_cpu"),
        "pcie_aer": old.get("pcie_aer"),
        "gpu_metrics_struct": old.get("gpu_metrics_struct"),
        "horas_gpu_projetadas": _num(ex.get("est_gpu_engine_hours_since_install")),
        "aviso_horas": (
            "A cifra de horas de GPU do protótipo multiplica a carga de uma sessão "
            "pelo tempo ligado do computador; não é um contador da placa."
        ),
    }
    return {
        "legacy_path": os.path.abspath(path),
        "legacy_sha256": sha256_file(path),
        "ident": ident,
        "leitura": leitura,
        "clocks": clocks,
        "stress": stress,
        "log": log_info,
        "contexto": contexto,
        "meta_antiga": meta,
    }


# --- CSV, SVG, HTML ----------------------------------------------------------


CSV_FIELDS = [
    "t_iso",
    "t_s",
    "temp_edge_c",
    "temp_junction_c",
    "temp_mem_c",
    "power_avg_w",
    "power_cap_w",
    "power_cap_default_w",
    "power_cap_max_w",
    "gpu_busy_percent",
    "fan_rpm",
    "fan_pwm",
    "sclk_mhz",
    "mclk_mhz",
    "sclk_hwmon_mhz",
    "mclk_hwmon_mhz",
]


def csv_texto(rows):
    buf = io.StringIO(newline="\n")
    writer = csv.DictWriter(
        buf, fieldnames=CSV_FIELDS, extrasaction="ignore", lineterminator="\n"
    )
    writer.writeheader()
    for row in rows:
        writer.writerow({k: ("" if row.get(k) is None else row.get(k)) for k in CSV_FIELDS})
    return buf.getvalue()


def write_csv(path, rows):
    seg.escrever_exclusivo(path, csv_texto(rows), texto=True)


def _series_points(rows, key, width, height, pad=28):
    vals = []
    for i, row in enumerate(rows):
        v = row.get(key)
        if isinstance(v, (int, float)):
            vals.append((i, float(v)))
    return vals


def svg_lines(rows, series, width=920, height=240):
    """series: list of (key, color, label). Sem dois pontos reais, não desenha curva."""
    if len(rows) < 2:
        return (
            '<svg class="chart" viewBox="0 0 920 80" width="920" height="80" role="img">'
            '<text x="16" y="46" fill="#52616b" font-size="16">gráfico não disponível</text>'
            "</svg>"
        )
    prepared = []
    for key, color, label in series:
        pts = _series_points(rows, key, width, height)
        if len(pts) >= 2:
            prepared.append((key, color, label, pts))
    if not prepared:
        return (
            '<svg class="chart" viewBox="0 0 920 80" width="920" height="80" role="img">'
            '<text x="16" y="46" fill="#52616b" font-size="16">gráfico não disponível — série sem duas leituras</text>'
            "</svg>"
        )
    allv = [v for _, _, _, pts in prepared for _, v in pts]
    vmin, vmax = min(allv), max(allv)
    if vmax == vmin:
        vmax = vmin + 1
    pad = 28
    n = len(rows)

    def xy(i, v):
        x = pad + (width - 2 * pad) * (i / (n - 1))
        y = pad + (height - 2 * pad) * (1 - (v - vmin) / (vmax - vmin))
        return x, y

    parts = [
        f'<svg class="chart" viewBox="0 0 {width} {height}" width="{width}" height="{height}" role="img">'
        f'<rect width="{width}" height="{height}" fill="#f7fafb"/>'
        f'<text x="{pad}" y="18" fill="#52616b" font-size="12">{esc(show(vmax, digits=0))} máx</text>'
        f'<text x="{pad}" y="{height - 8}" fill="#52616b" font-size="12">{esc(show(vmin, digits=0))} mín</text>'
    ]
    legend_x = width - 280
    for idx, (key, color, label, pts) in enumerate(prepared):
        coords = " ".join(f"{xy(i, v)[0]:.1f},{xy(i, v)[1]:.1f}" for i, v in pts)
        parts.append(
            f'<polyline fill="none" stroke="{color}" stroke-width="2.4" points="{coords}"/>'
        )
        parts.append(
            f'<text x="{legend_x}" y="{18 + idx * 16}" fill="{color}" font-size="13">{esc(label)}</text>'
        )
    parts.append("</svg>")
    return "".join(parts)


CSS = """
:root {
  --ink: #14202b;
  --muted: #52616b;
  --line: #d5e0e6;
  --paper: #ffffff;
  --bg: #e7eef2;
  --teal: #0f6e6b;
  --amber: #8a5a00;
  --red: #9f1239;
  --green: #166534;
}
* { box-sizing: border-box; }
body {
  margin: 0;
  background: var(--bg);
  color: var(--ink);
  font-family: "Segoe UI", "Helvetica Neue", Arial, sans-serif;
  line-height: 1.45;
}
.wrap { max-width: 980px; margin: 0 auto; padding: 28px 20px 64px; }
header.top {
  display: flex;
  justify-content: space-between;
  gap: 16px;
  align-items: flex-end;
  border-bottom: 3px solid var(--ink);
  padding-bottom: 14px;
  margin-bottom: 18px;
}
.brand { display: flex; gap: 10px; align-items: center; }
.mark {
  width: 36px; height: 36px; background: var(--ink); color: white;
  display: grid; place-items: center; font-weight: 700; letter-spacing: 0.5px;
}
.brand strong { font-size: 22px; letter-spacing: -0.4px; }
.brand span { display: block; color: var(--muted); font-size: 13px; }
.banner {
  background: #fff7e8;
  border: 1px solid #e6c98a;
  color: #6a4b00;
  padding: 12px 14px;
  margin: 0 0 16px;
  font-weight: 650;
}
section {
  background: var(--paper);
  border: 1px solid var(--line);
  padding: 16px 18px;
  margin: 0 0 14px;
}
h1 { font-size: 26px; line-height: 1.15; margin: 0 0 6px; }
h2 { font-size: 16px; margin: 0 0 10px; }
p { margin: 0 0 8px; }
.muted { color: var(--muted); }
summary { cursor: pointer; min-height: 44px; padding: 10px 0; }
summary:hover { color: var(--teal); }
summary:focus-visible { outline: 2px solid var(--teal); outline-offset: 2px; }
.kernel-table { overflow-x: auto; }
table { width: 100%; border-collapse: collapse; font-size: 14px; }
th, td { text-align: left; padding: 6px 8px; border-bottom: 1px solid var(--line); vertical-align: top; }
th { font-size: 12px; letter-spacing: 0.04em; text-transform: uppercase; color: var(--muted); }
.badge {
  display: inline-block;
  padding: 4px 8px;
  border-radius: 999px;
  font-weight: 700;
  font-size: 13px;
}
.st-aprovado { background: #dcfce7; color: var(--green); }
.st-atencao { background: #fef3c7; color: var(--amber); }
.st-reprovado { background: #ffe4e6; color: var(--red); }
.st-inconclusivo, .st-nao_disponivel, .tag { background: #eef2f4; color: var(--ink); }
.veredito {
  font-size: 28px;
  font-weight: 800;
  letter-spacing: -0.4px;
  margin: 0;
}
.charts svg { max-width: 100%; height: auto; }
.foto { max-width: 280px; border: 1px solid var(--line); }
.card-scroll { overflow: auto; background: #d5dee4; padding: 16px; }
.social-card {
  width: 1080px;
  height: 1350px;
  background: #14202b;
  color: #f4f7f8;
  padding: 72px;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
}
.social-card .mark { background: #f4f7f8; color: #14202b; }
.social-card { overflow: hidden; }
.social-card h3 {
  font-size: 40px; line-height: 1.15; margin: 18px 0; font-weight: 750;
  max-height: 4.6em; overflow: hidden;
}
.social-card .big {
  font-size: 72px;
  font-weight: 800;
  letter-spacing: -1px;
  margin: 0;
}
.social-card .sub { color: #c5d0d6; font-size: 28px; margin: 0; }
.social-card ul { list-style: none; padding: 0; margin: 28px 0 0; }
.social-card li { font-size: 30px; padding: 10px 0; border-top: 1px solid #2c3d49; }
.pill {
  display: inline-block;
  border: 1px solid #c5d0d6;
  padding: 6px 12px;
  letter-spacing: 0.08em;
  font-size: 18px;
}
footer.note { color: var(--muted); font-size: 13px; }
code { font-family: ui-monospace, Consolas, monospace; font-size: 12px; }
"""


def badge(status):
    label = STATUS_PT.get(status, status)
    return f'<span class="badge st-{esc(status)}">{esc(label)}</span>'


def row(label, value, origem):
    return (
        "<tr><td>" + esc(label) + "</td><td>" + esc(value if value not in (None, "") else NA)
        + "</td><td>" + esc(origem) + "</td></tr>"
    )


def mask_serial(serial, vitrine):
    if not serial:
        return seg.SERIAL_AUSENTE
    return seg.serial_publico(serial) if vitrine else str(serial)


def kernel_data(data):
    if not data:
        return "não lido"
    try:
        return datetime.fromisoformat(data).strftime("%d/%m/%Y %H:%M")
    except (ValueError, TypeError):
        return "não lido"


def kernel_html(log):
    total = log.get("total")
    inicio = kernel_data(log.get("inicio_registro"))
    linha = f"{total} erros desde {inicio}" if total is not None else f"erros não lidos desde {inicio}"
    if log.get("incompleto"):
        linha += " (registro incompleto)"
    linhas = []
    for item in log.get("por_tipo") or []:
        linhas.append(
            "<tr>" + "".join("<td>" + esc(valor) + "</td>" for valor in (
                item["tipo"], item["quantidade"], kernel_data(item.get("primeira")), kernel_data(item.get("ultima")),
            )) + "</tr>"
        )
    if not linhas:
        linhas.append('<tr><td colspan="4">' + ("Nenhum erro registrado nessa coleta." if total == 0 else "Registro não lido por inteiro.") + '</td></tr>')
    return (
        "<details><summary>" + esc(linha) + "</summary>"
        '<div class="kernel-table"><table><tr><th>Tipo de erro</th><th>Quantidade</th>'
        '<th>Primeira ocorrência</th><th>Última ocorrência</th></tr>'
        + "".join(linhas) + "</table></div></details>"
    )


def prov_rows(prov, fotos, vitrine):
    def cell(label, value, declared=True):
        if value is None or value == "":
            return row(label, NAO_INFORMADO, "ausente")
        origem = "declarado pelo vendedor" if declared else "medido"
        shown = value
        if isinstance(value, bool):
            shown = "sim" if value else "não"
        elif label == "Preço pago" and isinstance(value, (int, float)):
            shown = f"R$ {value:.0f}" if float(value).is_integer() else f"R$ {value}"
        return row(label, shown, origem)

    if vitrine:
        rows = [
            cell("Nota fiscal presente", prov.get("nota_fiscal_presente")),
            cell("Caixa presente", prov.get("caixa_presente")),
            cell("Uso em mineração", prov.get("mineracao")),
        ]
        by_papel = {f["papel"]: f for f in fotos}
        for papel in seg.FOTOS_PUBLICAS:
            foto = by_papel.get(papel)
            if not foto:
                rows.append(row(f"Foto {papel}", "não anexada", "ausente"))
                continue
            rows.append(row(f"Foto {papel}", "anexada no pacote público", "medido"))
        return "".join(rows)

    rows = [
        cell("Data de compra", prov.get("data_compra")),
        cell("Loja", prov.get("loja")),
        cell("Preço pago", prov.get("preco_pago_brl")),
        cell("Nota fiscal presente", prov.get("nota_fiscal_presente")),
        cell("Arquivo da nota", prov.get("nota_fiscal_arquivo")),
        cell("SHA-256 da nota", prov.get("nota_fiscal_sha256")),
        cell("Caixa presente", prov.get("caixa_presente")),
        cell("Acessórios", prov.get("acessorios")),
        cell("Horas aproximadas de uso", prov.get("horas_uso_aprox")),
        cell("Uso em mineração", prov.get("mineracao")),
    ]
    by_papel = {f["papel"]: f for f in fotos}
    for papel in FOTO_PAPEIS:
        foto = by_papel.get(papel)
        if not foto:
            rows.append(row(f"Foto {papel}", "não anexada", "ausente"))
            continue
        rows.append(row(
            f"Foto {papel}",
            f'{foto["nome"]} · SHA-256 {foto["sha256"]}',
            "medido",
        ))
    return "".join(rows)


def foto_gallery(fotos, vitrine):
    bits = []
    permitidos = seg.FOTOS_PUBLICAS if vitrine else FOTO_PAPEIS
    for foto in fotos:
        if foto["papel"] not in permitidos:
            continue
        src = "fotos/" + esc(foto["nome"]) if vitrine else esc(foto.get("arquivo") or "")
        bits.append(
            f'<figure><img class="foto" alt="{esc(foto["papel"])}" src="{src}"/>'
            f'<figcaption>{esc(foto["papel"])}</figcaption></figure>'
        )
    return "".join(bits) or f"<p>{esc(NA)} — nenhuma foto anexada nesta emissão.</p>"


def render_html(data, vitrine=False):
    ident = data["ident"]
    leitura = data["leitura"]
    clocks = data["clocks"]
    stress = data["stress"]
    verdict = data["veredito"]
    meta = data["meta"]
    title = "Laudo de placa de vídeo — MekLaudo"
    if vitrine:
        title += " (vitrine)"
    banner = ""
    if meta.get("previa"):
        banner = f'<p class="banner">{esc(PREVIEW_MARK)}. Esta página não é o laudo definitivo de venda. O que não foi medido está como «{esc(NA)}».</p>'
    crit_rows = []
    for c in verdict["criterios"]:
        detalhe = kernel_html(data.get("log_amdgpu") or {}) if c["id"] == "amdgpu_log" else esc(c["detalhe"])
        crit_rows.append(
            "<tr><td>" + esc(c["rotulo"]) + "</td><td>" + badge(c["status"])
            + "</td><td>" + detalhe + "</td></tr>"
        )
    pp_s = ", ".join(
        f'{r["mhz"]:.0f} MHz' + (" *" if r["ativo"] else "") for r in clocks.get("pp_dpm_sclk") or []
    ) or NA
    pp_m = ", ".join(
        f'{r["mhz"]:.0f} MHz' + (" *" if r["ativo"] else "") for r in clocks.get("pp_dpm_mclk") or []
    ) or NA
    link_now = " / ".join(
        p for p in (
            show(ident.get("link_speed_current")),
            ("x" + str(ident["link_width_current"])) if ident.get("link_width_current") else None,
        ) if p and p != NA
    ) or NA
    link_max = " / ".join(
        p for p in (
            show(ident.get("link_speed_max")),
            ("x" + str(ident["link_width_max"])) if ident.get("link_width_max") else None,
        ) if p and p != NA
    ) or NA
    samples = data.get("_amostras") or stress.get("amostras") or []
    chart_t = svg_lines(samples, [
        ("temp_edge_c", "#0f6e6b", "edge"),
        ("temp_junction_c", "#c2410c", "junction"),
        ("temp_mem_c", "#6d28d9", "mem"),
    ])
    chart_p = svg_lines(samples, [
        ("sclk_mhz", "#0369a1", "sclk pp_dpm"),
        ("power_avg_w", "#14202b", "potência W"),
    ])
    ctx = data.get("contexto")
    ctx_html = ""
    if ctx and not vitrine:
        horas = ctx.get("horas_gpu_projetadas")
        ctx_html = (
            "<section><h2>Contexto da coleta antiga</h2>"
            f"<p>Medido em {esc(show(ctx.get('medido_em')))} "
            f"({esc(show(ctx.get('os_kernel')))}).</p>"
            f"<p>Horas de motor gráfico projetadas pelo protótipo: {esc(show(horas, 'h'))}. "
            f"{esc(ctx.get('aviso_horas') or '')}</p>"
            "<p class=\"muted\">Esses números não entram no veredito. O selo de aprovação do HTML antigo era texto fixo.</p>"
            "</section>"
        )
    aer = (ctx or {}).get("pcie_aer") if ctx else None
    aer_txt = NA
    if isinstance(aer, dict):
        def tot(block, key):
            b = aer.get(block) or {}
            v = b.get(key)
            return show(v, digits=0)
        aer_txt = (
            f"corretos {tot('aer_dev_correctable', 'TOTAL_ERR_COR')}, "
            f"não fatais {tot('aer_dev_nonfatal', 'TOTAL_ERR_NONFATAL')}, "
            f"fatais {tot('aer_dev_fatal', 'TOTAL_ERR_FATAL')}"
        )
    card_model = ident.get("model") or NA
    card_sub = ident.get("subsystem") or NA
    vram_line = show(stress.get("vram_erros"), "erros" if stress.get("vram_erros") not in (None, 1) else "erro", digits=0)
    if stress.get("vram_erros") is None:
        vram_line = NA
    social = f"""
<div class="card-scroll">
  <article class="social-card" aria-label="card 1080 por 1350">
    <div>
      <div class="brand"><div class="mark">M</div><div><strong>MekLaudo</strong><span>laudo de placa de vídeo</span></div></div>
      {'<p class="pill">PRÉVIA HISTÓRICA</p>' if meta.get('previa') else '<p class="pill">MEDIÇÃO</p>'}
      <h3>{esc(card_model)}</h3>
      <p class="sub">{esc(card_sub)}</p>
    </div>
    <div>
      <p class="sub">Veredito</p>
      <p class="big">{esc(STATUS_PT.get(verdict['geral'], verdict['geral']))}</p>
      <ul>
        <li>Junction na carga: {esc(show((stress.get('agregados') or {}).get('junction_max_c'), '°C'))}</li>
        <li>Delta edge × junction: {esc(show((stress.get('agregados') or {}).get('delta_max_c'), '°C'))}</li>
        <li>VRAM: {esc(vram_line)}</li>
      </ul>
    </div>
    <p class="sub">Verde só com estresse, VRAM e log. O que falta fica como não disponível.</p>
  </article>
</div>
"""
    kind = "Vitrine pública" if vitrine else "Laudo completo"
    anexo_nota = ""
    if meta.get("anexado_em"):
        anexo_nota = (
            '<p class="muted">Fotos anexadas em '
            + esc(meta.get("anexado_em"))
            + " sem nova medição. A data da medição continua "
            + esc(meta.get("generated_at") or "")
            + ". SHA-256 do manifest original: "
            + esc(meta.get("manifest_original_sha256") or NAO_INFORMADO)
            + ".</p>"
        )
    html_doc = f"""<!DOCTYPE html>
<html lang="pt-BR">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(title)}</title>
<style>{CSS}</style>
</head>
<body>
<div class="wrap">
<header class="top">
  <div class="brand"><div class="mark">M</div><div><strong>MekLaudo</strong><span>{esc(kind)}</span></div></div>
  <div>
    <p class="muted">Veredito</p>
    <p class="veredito" id="veredito">{esc(STATUS_PT.get(verdict['geral'], verdict['geral']))}</p>
  </div>
</header>
{banner}
<section>
  <h1>{esc(card_model)}</h1>
  <p>{esc(card_sub)}</p>
  <p class="muted">{'Emissão ' + esc(meta.get('generated_at') or '') if vitrine else 'Emissão ' + esc(meta.get('generated_at') or '') + ' · ' + esc(meta.get('os_kernel') or NA)}</p>
</section>
<section>
  <h2>1. Identificação <span class="badge tag">medido</span></h2>
  <table>
    <tr><th>Campo</th><th>Valor</th><th>Origem</th></tr>
    {row('Modelo (lspci)', ident.get('model'), 'medido')}
    {row('Subsistema', ident.get('subsystem'), 'medido')}
    {row('Vendor PCI', ident.get('vendor_id'), 'medido')}
    {row('Device PCI', ident.get('device_id'), 'medido')}
    {row('Revisão', ident.get('revision'), 'medido')}
    {row('Subsystem vendor', ident.get('subsystem_vendor'), 'medido')}
    {row('Subsystem device', ident.get('subsystem_device'), 'medido')}
    {row('Firmware (VBIOS)', ident.get('vbios_version') or 'não lido', 'medido' if ident.get('vbios_version') not in (None, '', 'não lido') else 'ausente')}
    {row('Número de série da placa', mask_serial(ident.get('serial'), vitrine), 'medido' if ident.get('serial') else 'ausente')}
    {'' if vitrine else row('unique_id do driver (não é o da etiqueta)', ident.get('gpu_unique_id'), 'medido' if ident.get('gpu_unique_id') else 'ausente')}
    {row('PCIe negociado', link_now, 'medido')}
    {row('PCIe máximo', link_max, 'medido' if link_max != NA else 'ausente')}
    {row('BDF', ident.get('pci_bdf'), 'medido')}
    {row('VRAM', show(ident.get('vram_total_mib'), 'MiB', 0) + (' · ' + str(ident.get('vram_vendor')) if ident.get('vram_vendor') else ''), 'medido')}
    {row('Erros PCIe AER (informação, não substitui o log amdgpu)', aer_txt, 'medido' if aer else 'ausente')}
  </table>
  <p class="muted">{esc(FIRMWARE_NOTA)}</p>
  <p class="muted">O texto do lspci pode citar mais de um nome comercial. O laudo não escolhe um SKU além dessa string e do subsistema.</p>
</section>
<section>
  <h2>2. Sensores</h2>
  <p class="muted">{esc(leitura.get('nota') or 'Leitura pontual no início da coleta. O critério usa o pico da carga, mais abaixo.')}</p>
  <table>
    <tr><th>Sensor</th><th>Leitura pontual</th><th>Origem</th></tr>
    {row('Edge', show(leitura.get('temp_edge_c'), '°C'), 'medido' if leitura.get('temp_edge_c') is not None else 'ausente')}
    {row('Origem dos limites', (stress.get('limites') or {}).get('junction_fonte'), 'medido / critério')}
    {row('Origem do teto de potência', (stress.get('limites') or {}).get('power_fonte'), 'medido')}
    {row('Junction / hotspot', show(leitura.get('temp_junction_c'), '°C'), 'medido' if leitura.get('temp_junction_c') is not None else 'ausente')}
    {row('Memória', show(leitura.get('temp_mem_c'), '°C'), 'medido' if leitura.get('temp_mem_c') is not None else 'ausente')}
    {row('Potência', show(leitura.get('power_avg_w'), 'W'), 'medido' if leitura.get('power_avg_w') is not None else 'ausente')}
    {row('Teto de potência', show(leitura.get('power_cap_w'), 'W'), 'medido' if leitura.get('power_cap_w') is not None else 'ausente')}
    {row('Ventoinha', show(leitura.get('fan_rpm'), 'RPM'), 'medido' if leitura.get('fan_rpm') is not None else 'ausente')}
    {row('PWM', show(leitura.get('fan_pwm'), digits=0), 'medido' if leitura.get('fan_pwm') is not None else 'ausente')}
    {row('SCLK hwmon', show(leitura.get('sclk_hwmon_mhz'), 'MHz', 0), 'medido' if leitura.get('sclk_hwmon_mhz') is not None else 'ausente')}
    {row('MCLK hwmon', show(leitura.get('mclk_hwmon_mhz'), 'MHz', 0), 'medido' if leitura.get('mclk_hwmon_mhz') is not None else 'ausente')}
    {row('SCLK pp_dpm ativo', show(clocks.get('sclk_mhz'), 'MHz', 0), 'medido' if clocks.get('sclk_mhz') is not None else 'ausente')}
    {row('MCLK pp_dpm ativo', show(clocks.get('mclk_mhz'), 'MHz', 0), 'medido' if clocks.get('mclk_mhz') is not None else 'ausente')}
    {row('Tabela pp_dpm_sclk', pp_s, 'medido' if clocks.get('pp_dpm_sclk') else 'ausente')}
    {row('Tabela pp_dpm_mclk', pp_m, 'medido' if clocks.get('pp_dpm_mclk') else 'ausente')}
    {row('VDDGFX', show(leitura.get('vddgfx_mv'), 'mV', 0), 'medido' if leitura.get('vddgfx_mv') is not None else 'ausente')}
  </table>
</section>
<section>
  <h2>3. Estresse e veredito</h2>
  <p>Carga 3D: {esc(show(stress.get('ferramenta_3d')))}. VRAM: {esc(show(stress.get('ferramenta_vram')))}. Duração pedida: {esc(show(stress.get('duracao_pedida_s'), 's', 0))}. Duração efetiva: {esc(show(stress.get('duracao_s'), 's', 0) if stress.get('executado') else NA)}. Amostras: {esc(show((stress.get('agregados') or {}).get('n'), digits=0) if stress.get('executado') else NA)}.</p>
  <p>Corte de segurança (teto registrado, por 5 leituras ou 5 s): {esc('disparou' if stress.get('corte_seguranca') else ('não disparou' if stress.get('executado') else NA))}.</p>
  <table>
    <tr><th>Critério</th><th>Resultado</th><th>Detalhe</th></tr>
    {''.join(crit_rows)}
  </table>
  <p class="muted">Delta: ≤18 °C aprovado, 19 a 25 °C atenção, acima de 25 °C reprovado. Junction: até o teto de aprovação registrado (no máximo 92 °C) aprovado, abaixo do teto de corte atenção, no teto de corte (no máximo 105 °C) reprovado. VRAM: 0 erros aprovado. Comparação sem arredondar para inteiro antes.</p>
</section>
<section class="charts">
  <h2>4. Telemetria 1 Hz</h2>
  <p>Temperatura × tempo (edge, junction, memória)</p>
  {chart_t}
  <p>Clock (pp_dpm sclk) e potência × tempo</p>
  {chart_p}
  <p class="muted">Arquivo telemetria.csv ao lado. Campo vazio no CSV é sensor ausente, não zero.</p>
</section>
<section>
  <h2>5. Procedência</h2>
  <p class="muted">«Declarado pelo vendedor» não foi medido por este script. «Medido» é hash de arquivo presente na pasta de fotos.</p>
  <table>
    <tr><th>Campo</th><th>Valor</th><th>Origem</th></tr>
    {prov_rows(data.get('proveniencia') or {}, data.get('fotos') or [], vitrine)}
  </table>
  {foto_gallery(data.get('fotos') or [], vitrine)}
  {anexo_nota}
  {'' if vitrine else '<p>' + esc(NAO_INFORMADO if (data.get('proveniencia') or {}).get('observacao') in (None, '') else (data.get('proveniencia') or {}).get('observacao')) + '</p>'}
</section>
<section>
  <h2>6. Card para rede social (1080×1350)</h2>
  <p class="muted">Recorte exatamente este quadro. Ele não usa verde quando o veredito não é aprovado.</p>
  {social}
</section>
{ctx_html}
<footer class="note">
  <p>Integridade: SHA-256 de cada arquivo está em manifest.json. Este HTML não inclui o próprio hash.</p>
  <p>Ferramenta {esc(TOOL)}. O campo driver do JSON é o link do sysfs; sem essa leitura ele fica vazio.</p>
</footer>
</div>
</body>
</html>
"""
    return html_doc


def texto_sem_dados_locais(texto):
    """Remove identidade do computador; mantém números e identidade da GPU."""
    host = platform.node()
    for valor in (host, host.split(".")[0], getpass.getuser()):
        if valor:
            texto = re.sub(r"(?<![\w-])" + re.escape(valor) + r"(?![\w-])", "[local]", texto)
    texto = re.sub(r"/(?:home|mnt|media|tmp|root)/[^\s\"'<>),;]+", "[caminho local]", texto)
    texto = re.sub(r"(?i)(?<![\w:])(?:[0-9a-f]{2}:){5}[0-9a-f]{2}(?![\w:])", "[MAC]", texto)
    def endereco(match):
        valor = match.group()
        try:
            ipaddress.ip_address(valor)
        except ValueError:
            return valor
        return "[IP]"
    texto = re.sub(r"(?<![\w.:])(?:[0-9]{1,3}\.){3}[0-9]{1,3}(?![\w.:])|(?<![\w:])[0-9a-fA-F]*:[0-9a-fA-F:]+(?:%[\w]+)?(?![\w:])", endereco, texto)
    return texto


def dados_sem_identidade_local(value):
    if isinstance(value, dict):
        return {k: (v if k in ("serial", "gpu_unique_id") else dados_sem_identidade_local(v))
                for k, v in value.items()
                if k not in ("hostname", "proveniencia_arquivo", "fonte_previa")}
    if isinstance(value, list):
        return [dados_sem_identidade_local(v) for v in value]
    if isinstance(value, str):
        return texto_sem_dados_locais(value)
    return value


def build_report(ident, leitura, clocks, stress, log_info, proveniencia, fotos, contexto, previa, meta_extra):
    ident = dict(ident)
    ident["vbios_version"] = ident.get("vbios_version") or "não lido"
    ident["firmware_nota"] = FIRMWARE_NOTA
    ident["serial_nota"] = None if ident.get("serial") else seg.SERIAL_AUSENTE
    log_info = {"total": None, "inicio_registro": None, "por_tipo": [], **log_info}
    agreg = stress.get("agregados") or agregados(stress.get("amostras") or [])
    stress = dict(stress)
    stress["agregados"] = agreg
    termica_ok = (
        bool(stress.get("janela_ok"))
        and seg.janela_valida(stress.get("duracao_pedida_s"), stress.get("sob_carga_s"), stress.get("cobertura"))
        and carga_termica_suficiente(stress.get("amostras") or [], stress.get("limites"))
        and not stress.get("motivo")
        and not stress.get("falha_3d")
        and bool((ident or {}).get("placa_confirmada"))
    )
    if stress.get("corte_seguranca"):
        termica_ok = True
    veredito = avaliar(stress, log_info, termica_ok)
    now = datetime.now().astimezone()
    meta = {
        "generated_at": now.isoformat(timespec="seconds"),
        "os_kernel": f"{platform.system()} {platform.release()} ({platform.machine()})",
        "driver": (ident or {}).get("driver"),
        "tool": TOOL,
        "previa": bool(previa),
        "marca_previa": PREVIEW_MARK if previa else None,
    }
    meta.update(meta_extra or {})
    body = {
        "meta": meta,
        "ident": ident,
        "leitura": leitura,
        "clocks": {
            "pp_dpm_sclk": clocks.get("pp_dpm_sclk") or [],
            "pp_dpm_mclk": clocks.get("pp_dpm_mclk") or [],
            "sclk_mhz": clocks.get("sclk_mhz"),
            "mclk_mhz": clocks.get("mclk_mhz"),
            "sclk_hwmon_mhz": clocks.get("sclk_hwmon_mhz"),
            "mclk_hwmon_mhz": clocks.get("mclk_hwmon_mhz"),
        },
        "stress": {
            k: v for k, v in stress.items() if k != "amostras"
        },
        "amostras_n": len(stress.get("amostras") or []),
        "log_amdgpu": log_info,
        "veredito": veredito,
        "proveniencia": proveniencia,
        "fotos": [
            {k: f.get(k) for k in ("papel", "nome", "sha256", "bytes", "arquivo")}
            for f in fotos
        ],
        "contexto": contexto,
    }
    body = dados_sem_identidade_local(body)
    canonical = json.dumps(body, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
    body["meta"]["audit_sha256"] = sha256_bytes(canonical)
    body["_amostras"] = stress.get("amostras") or []
    body["_fotos_bin"] = [
        {"papel": foto.get("papel"), "nome": foto.get("nome"), "publico": foto.get("publico")}
        for foto in fotos
        if foto.get("publico")
    ]
    return body


def _json_texto(obj):
    return json.dumps(obj, indent=2, ensure_ascii=False, default=str) + "\n"


# Os 12 primeiros hex do SHA-256 do manifest, em três grupos. Não é assinatura.
_GLIFO = {
    "0": (" ███ ", "█   █", "█   █", "█   █", " ███ "),
    "1": ("  █  ", " ██  ", "  █  ", "  █  ", " ███ "),
    "2": (" ███ ", "    █", " ███ ", "█    ", "█████"),
    "3": ("████ ", "    █", " ███ ", "    █", "████ "),
    "4": ("█   █", "█   █", "█████", "    █", "    █"),
    "5": ("█████", "█    ", "████ ", "    █", "████ "),
    "6": (" ███ ", "█    ", "████ ", "█   █", " ███ "),
    "7": ("█████", "    █", "   █ ", "  █  ", "  █  "),
    "8": (" ███ ", "█   █", " ███ ", "█   █", " ███ "),
    "9": (" ███ ", "█   █", " ████", "    █", " ███ "),
    "A": (" ███ ", "█   █", "█████", "█   █", "█   █"),
    "B": ("████ ", "█   █", "████ ", "█   █", "████ "),
    "C": (" ███ ", "█    ", "█    ", "█    ", " ███ "),
    "D": ("████ ", "█   █", "█   █", "█   █", "████ "),
    "E": ("█████", "█    ", "███  ", "█    ", "█████"),
    "F": ("█████", "█    ", "███  ", "█    ", "█    "),
    "-": ("     ", "     ", " ███ ", "     ", "     "),
}


def codigo_de_digest(digest):
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", digest):
        raise SystemExit("SHA-256 do manifest inválido.")
    bloco = digest[:12].upper()
    return bloco[0:4] + "-" + bloco[4:8] + "-" + bloco[8:12]


def normalizar_codigo(texto):
    if not isinstance(texto, str) or not texto.strip():
        raise SystemExit("Informe o código de conferência, no formato XXXX-XXXX-XXXX.")
    limpo = re.sub(r"[\s\-]", "", texto.strip())
    if not re.fullmatch(r"[0-9A-Fa-f]{12}", limpo):
        raise SystemExit(
            "O código de conferência precisa ter 12 caracteres hexadecimais, no formato XXXX-XXXX-XXXX."
        )
    bloco = limpo.upper()
    return bloco[0:4] + "-" + bloco[4:8] + "-" + bloco[8:12]


def letras_grandes(texto):
    linhas = ["", "", "", "", ""]
    for caractere in texto:
        glifo = _GLIFO.get(caractere)
        if glifo is None:
            raise SystemExit("O código de conferência tem um caractere que não entra no cartaz.")
        for indice, pedaco in enumerate(glifo):
            linhas[indice] += pedaco + " "
    return "\n".join(linha.rstrip() for linha in linhas)


def banner_codigo(digest, codigo):
    return (
        "\n"
        + ("=" * 72)
        + "\nCÓDIGO DE CONFERÊNCIA\nAnote fora deste computador.\n\n"
        + letras_grandes(codigo)
        + "\n\n"
        + codigo
        + "\nSHA-256 do manifest.json:\n"
        + digest
        + "\nIsto mostra que o pacote não mudou depois da anotação.\n"
        + "Não é assinatura digital.\n"
        + ("=" * 72)
        + "\n"
    )


def mostrar_codigo(digest, codigo):
    print(banner_codigo(digest, codigo))


def _hash_nome(raiz, nome):
    path = os.path.join(raiz, nome.replace("/", os.sep))
    if not seg.arquivo_regular(path):
        return None
    return {
        "nome": nome.replace("\\", "/"),
        "sha256": sha256_file(path),
        "bytes": os.path.getsize(path),
    }


def _dados_anexo(report):
    meta = report.get("meta") or {}
    extra = {}
    if meta.get("anexado_em"):
        extra["anexado_em"] = meta["anexado_em"]
    if meta.get("manifest_original_sha256"):
        extra["manifest_original_sha256"] = meta["manifest_original_sha256"]
    return extra


def write_outputs(report, out_dir, csv_rows, extras=(), csv_bytes=None):
    if os.path.islink(out_dir) or not os.path.isdir(out_dir):
        raise SystemExit("a pasta de saída precisa existir e não ser um link")
    report = dados_sem_identidade_local(report)
    body = {k: v for k, v in report.items() if not str(k).startswith("_")}
    body["meta"] = {k: v for k, v in body["meta"].items() if k != "audit_sha256"}
    report["meta"]["audit_sha256"] = sha256_bytes(json.dumps(body, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8"))
    # Saídas de programas podem incluir caminhos de instalação e endereços.
    for nome in ("estresse-3d.log", "estresse-vram.log", "identidade-vulkan.txt", *extras):
        path = os.path.join(out_dir, nome)
        if seg.arquivo_regular(path):
            bruto = seg.ler_regular(path).decode("utf-8", errors="replace")
            if nome.endswith(".json"):
                limpo = _json_texto(dados_sem_identidade_local(json.loads(bruto)))
            else:
                limpo = texto_sem_dados_locais(bruto)
            with open(path, "w", encoding="utf-8") as output:
                output.write(limpo)
    publico_dir = os.path.join(out_dir, "publico")
    seg.criar_pasta_privada(publico_dir)
    fotos_pub = [
        foto for foto in (report.get("_fotos_bin") or [])
        if foto.get("papel") in seg.FOTOS_PUBLICAS and foto.get("publico")
    ]
    if fotos_pub:
        pub_fotos = os.path.join(publico_dir, "fotos")
        seg.criar_pasta_privada(pub_fotos)
        for foto in fotos_pub:
            seg.escrever_exclusivo(
                os.path.join(pub_fotos, foto["nome"]),
                foto["publico"],
                texto=False,
            )
    privado = {k: v for k, v in report.items() if not str(k).startswith("_")}
    seg.escrever_exclusivo(os.path.join(out_dir, "laudo.json"), _json_texto(privado), texto=True)
    if csv_bytes is None:
        write_csv(os.path.join(out_dir, "telemetria.csv"), csv_rows)
    else:
        seg.escrever_exclusivo(os.path.join(out_dir, "telemetria.csv"), csv_bytes, texto=False)
    seg.escrever_exclusivo(
        os.path.join(out_dir, "laudo.html"),
        render_html(report, vitrine=False),
        texto=True,
    )
    seg.escrever_exclusivo(
        os.path.join(publico_dir, "laudo-vitrine.html"),
        render_html(report, vitrine=True),
        texto=True,
    )
    nomes_pub = ["laudo-vitrine.html"]
    for foto in fotos_pub:
        nomes_pub.append("fotos/" + foto["nome"])
    man_pub = {
        "meklaudo": "laudo-gpu-vitrine",
        "gerado_em": report["meta"]["generated_at"],
        "previa": report["meta"]["previa"],
        "veredito": report["veredito"]["geral"],
        "arquivos": [item for item in (_hash_nome(publico_dir, nome) for nome in nomes_pub) if item],
    }
    man_pub.update(_dados_anexo(report))
    seg.escrever_exclusivo(
        os.path.join(publico_dir, "manifest.json"),
        _json_texto(man_pub),
        texto=True,
    )
    nomes = [
        "laudo.json",
        "laudo.html",
        "telemetria.csv",
        "publico/laudo-vitrine.html",
        "publico/manifest.json",
    ]
    for foto in fotos_pub:
        nomes.append("publico/fotos/" + foto["nome"])
    for foto in report.get("fotos") or []:
        if foto.get("arquivo"):
            nomes.append(foto["arquivo"].replace("\\", "/"))
    nomes.extend(("estresse-3d.log", "estresse-vram.log", "identidade-vulkan.txt"))
    nomes.extend(extras)
    arquivos = []
    vistos = set()
    for nome in nomes:
        nome = nome.replace("\\", "/")
        if nome in vistos:
            continue
        vistos.add(nome)
        item = _hash_nome(out_dir, nome)
        if item:
            arquivos.append(item)
    manifest = {
        "meklaudo": "laudo-gpu",
        "ident": {"serial": report["ident"].get("serial"), "gpu_unique_id": report["ident"].get("gpu_unique_id")},
        "gerado_em": report["meta"]["generated_at"],
        "previa": report["meta"]["previa"],
        "veredito": report["veredito"]["geral"],
        "audit_sha256_laudo_json": report["meta"]["audit_sha256"],
        "arquivos": arquivos,
    }
    manifest.update(_dados_anexo(report))
    caminho_manifest = os.path.join(out_dir, "manifest.json")
    seg.escrever_exclusivo(caminho_manifest, _json_texto(manifest), texto=True)
    digest_manifest, _bruto_manifest = seg.sha256_arquivo(caminho_manifest)
    codigo = codigo_de_digest(digest_manifest)
    # Fora do manifest: o arquivo guarda o hash do próprio manifest.
    seg.escrever_exclusivo(
        os.path.join(out_dir, "conferencia.txt"),
        "sha256_manifest="
        + digest_manifest
        + "\ncodigo="
        + codigo
        + "\nnota=Este código mostra que o pacote não mudou depois de anotado. Não é assinatura digital.\n",
        texto=True,
    )
    return {
        "json": os.path.join(out_dir, "laudo.json"),
        "html": os.path.join(out_dir, "laudo.html"),
        "vitrine": os.path.join(publico_dir, "laudo-vitrine.html"),
        "csv": os.path.join(out_dir, "telemetria.csv"),
        "manifest": caminho_manifest,
        "publico": publico_dir,
        "codigo": codigo,
        "manifest_sha256": digest_manifest,
    }


def collect_live(duration_s, skip_stress, out_dir, memtest_tar):
    card = find_amdgpu_card()
    dev_path = card["dev_path"]
    ident = read_identity(card["card_path"], dev_path)
    row, temps, power, clocks = snapshot(dev_path)
    leitura = {
        "temp_edge_c": row["temp_edge_c"],
        "temp_junction_c": row["temp_junction_c"],
        "temp_mem_c": row["temp_mem_c"],
        "power_avg_w": power["power_avg_w"],
        "power_cap_w": power["power_cap_w"],
        "power_cap_default_w": power["power_cap_default_w"],
        "power_cap_max_w": power["power_cap_max_w"],
        "fan_rpm": power["fan_rpm"],
        "fan_pwm": power["fan_pwm"],
        "sclk_hwmon_mhz": clocks["sclk_hwmon_mhz"],
        "mclk_hwmon_mhz": clocks["mclk_hwmon_mhz"],
        "vddgfx_mv": None,
        "temps_brutas": temps["temps_brutas"],
        "nota": "Leitura pontual antes da carga. Edge, junction e memória só aparecem se o hwmon tiver rótulo.",
    }
    hwmon = _hwmon_dir(dev_path)
    if hwmon:
        leitura["vddgfx_mv"] = _scaled(hwmon, "in0_input", 1.0)
    inicio = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S")
    boot = ler_kernel()
    if skip_stress:
        stress = empty_stress()
        stress["duracao_pedida_s"] = duration_s
        stress["motivo"] = "estresse desligado com --sem-estresse"
        stress["motivo_termico"] = stress["motivo"]
    else:
        stress = stress_run(dev_path, ident.get("pci_bdf"), duration_s, out_dir, memtest_tar)
    stress.setdefault("limites", limites_placa(dev_path))
    if not stress.get("agregados"):
        stress["agregados"] = agregados(stress.get("amostras") or [])
    janela = ler_kernel(inicio)
    log_info = seg.juntar_kernel([boot, janela], ident.get("pci_bdf"))
    return ident, leitura, clocks, stress, log_info


def assert_preview_files(out_dir):
    html_path = os.path.join(out_dir, "laudo.html")
    vit_path = os.path.join(out_dir, "publico", "laudo-vitrine.html")
    text = open(html_path, encoding="utf-8").read()
    vit = open(vit_path, encoding="utf-8").read()
    must = [
        PREVIEW_MARK,
        NA,
        "MekLaudo",
        "1080px",
        "1350px",
        "Procedência",
        "declarado pelo vendedor",
        "inconclusivo",
        "0000:05:00.0",
        "não é um contador da placa",
    ]
    missing = [m for m in must if m not in text]
    if missing:
        raise SystemExit("prévia sem trechos obrigatórios: " + ", ".join(missing))
    banned = ["APROVADA", "USO LEVE CERTIFICADO", "2750", "100% Íntegro", "Sem Overclock", "(Stock)"]
    bad = [b for b in banned if b in text]
    if bad:
        raise SystemExit("prévia ainda traz texto fixo do protótipo: " + ", ".join(bad))
    if 'id="veredito">inconclusivo' not in text:
        raise SystemExit("veredito da prévia não ficou inconclusivo")
    ident = json.loads(open(os.path.join(out_dir, "laudo.json"), encoding="utf-8").read())["ident"]
    for valor in (ident.get("serial"), ident.get("gpu_unique_id")):
        if valor and len(str(valor)) > 4 and str(valor) in vit:
            raise SystemExit("vitrine expôs identificador completo da placa")
    if "fotos/serial." in vit:
        raise SystemExit("vitrine expôs foto da etiqueta")
    if "ainda não foram anexadas" in vit:
        raise SystemExit("vitrine levou o texto livre da procedência")
    bruto = json.loads(open(os.path.join(out_dir, "laudo.json"), encoding="utf-8").read())
    if bruto["meta"].get("driver"):
        raise SystemExit("prévia cravou um driver que a evidência antiga não mediu")
    if bruto["ident"].get("placa_confirmada"):
        raise SystemExit("prévia confirmou a placa sem o link amdgpu")
    if bruto["veredito"]["geral"] != "inconclusivo":
        raise SystemExit("veredito JSON da prévia não ficou inconclusivo")
    man = json.loads(open(os.path.join(out_dir, "manifest.json"), encoding="utf-8").read())
    for item in man["arquivos"]:
        path = os.path.join(out_dir, item["nome"].replace("/", os.sep))
        digest = sha256_file(path)
        if digest != item["sha256"]:
            raise SystemExit("manifest não bate com " + item["nome"])
    print("[OK] prévia HTML e vitrine conferidas")


def _euid():
    geteuid = getattr(os, "geteuid", None)
    if geteuid is None:
        return 1
    return geteuid()


def garantir_pasta_nova(path):
    """Cria a pasta folha sem seguir link em nenhum ancestral."""
    path = os.path.abspath(path)
    drive, resto = os.path.splitdrive(path)
    atual = (drive + os.sep) if drive else os.sep
    partes = [parte for parte in resto.split(os.sep) if parte]
    faltantes = []
    for parte in partes:
        atual = os.path.join(atual, parte)
        if os.path.islink(atual):
            raise OSError("link no caminho: " + atual)
        if os.path.isdir(atual):
            continue
        if os.path.lexists(atual):
            raise OSError("já existe e não é pasta: " + atual)
        faltantes.append(atual)
    for pasta in faltantes[:-1]:
        os.mkdir(pasta, 0o700)
    return seg.criar_pasta_privada(path)


def autoteste_linux(memtest_tar):
    """Confere o Ubuntu sem ligar glmark2, vkmark nem o memtest. Sai 0 só se tudo passar."""
    itens = []
    try:
        seg.provar_encerramento()
        itens.append((True, "interrompi um processo de teste e ele saiu"))
    except Exception:
        itens.append((False, "não consegui interromper o processo de teste"))

    try:
        card = find_amdgpu_card()
    except Exception as exc:
        print("FALHOU — " + str(exc))
        return 1
    dev = card.get("dev_path") if card else None
    temps = read_temps_hwmon(dev) if dev else {"temp_junction_c": None, "fonte": None}
    if temps.get("fonte") and seg.numero_finito(temps.get("temp_junction_c")):
        itens.append((True, "li a temperatura da placa pelo nome (junction) no sensor amdgpu"))
    elif temps.get("fonte"):
        itens.append((False, "achei o sensor amdgpu, mas a temperatura junction não tem nome"))
    else:
        itens.append((False, "não li o sensor amdgpu da placa pelo nome"))
    if card and card.get("confirmada"):
        itens.append((True, f"AMD {card.get('vendor_id') or '0x1002'}:{(card.get('device_id') or '').removeprefix('0x')} em {card.get('pci_bdf')} no driver amdgpu"))
    else:
        itens.append((False, "não encontrei uma única AMD com o driver amdgpu (use --bdf)"))

    achadas = []
    if which("glmark2-drm"):
        achadas.append("glmark2-drm")
    if which("vkmark"):
        achadas.append("vkmark com KMS")
    if achadas:
        itens.append((True, "encontrei " + " e ".join(achadas) + ", sem ligar a placa"))
    else:
        itens.append((False, "falta glmark2-drm ou vkmark com KMS"))

    grafico = detectar_grafico()
    opcoes = candidatos_3d(30, grafico=grafico)
    rotulo = opcoes[0][1] if opcoes else ""
    itens.append(frase_backend(grafico, rotulo))

    if not memtest_tar:
        itens.append((False, "falta o arquivo oficial do teste de memória"))
    else:
        ok_tar, _detalhe = seg.conferir_memtest_tar(memtest_tar)
        if ok_tar:
            itens.append((True, "o arquivo de teste de memória confere com o oficial"))
        else:
            itens.append((False, "o arquivo de teste de memória não confere com o oficial"))

    journal = ler_kernel()
    if journal.get("ok"):
        itens.append((True, "li o diário do kernel"))
    else:
        itens.append((False, "não consegui ler o diário do kernel"))

    for passou, frase in itens:
        print(("PASSOU" if passou else "FALHOU") + " — " + frase)
    return 0 if itens and all(passou for passou, _frase in itens) else 1


def _arquivo_do_manifest(raiz, nome):
    if not isinstance(nome, str) or not nome:
        raise SystemExit("O manifest original tem um caminho vazio.")
    partes = nome.replace("\\", "/").split("/")
    if any(parte in ("", ".", "..") for parte in partes):
        raise SystemExit("O manifest original tem um caminho recusado.")
    atual = raiz
    for parte in partes:
        atual = os.path.join(atual, parte)
        if os.path.islink(atual):
            raise SystemExit("O pacote original tem um link em " + nome)
    absoluto = os.path.abspath(atual)
    if os.path.commonpath([os.path.abspath(raiz), absoluto]) != os.path.abspath(raiz):
        raise SystemExit("O manifest original escapa da pasta.")
    return atual


EVIDENCIAS_FIXAS = {
    "laudo.json", "laudo.html", "telemetria.csv", "publico/laudo-vitrine.html",
    "publico/manifest.json", "estresse-3d.log", "estresse-vram.log",
    "identidade-vulkan.txt", "evidencia-10-11.json",
}


def evidencia_permitida(nome):
    return nome in EVIDENCIAS_FIXAS or bool(re.fullmatch(
        r"(?:publico/)?fotos/(?:frente|verso|serial|caixa|nota)\.(?:jpg|jpeg|png)", nome or ""))


def empacotar_laudo(origem, destino, nome):
    """Lista fechada de evidências: nunca inclui a área de trabalho da carga."""
    raiz, digest = conferir_pacote_laudo(origem, permitir_trabalho=True)
    man = json.loads(seg.ler_regular(os.path.join(raiz, "manifest.json")))
    nomes = [item["nome"] for item in man["arquivos"]] + ["manifest.json", "conferencia.txt"]
    def cabecalho_publico(item):
        item.uid = item.gid = 0
        item.uname = item.gname = ""
        item.mtime = 0
        item.pax_headers = {}
        return item
    with open(destino, "wb") as output, gzip.GzipFile(filename="", mode="wb", fileobj=output, mtime=0) as compressed, tarfile.open(fileobj=compressed, mode="w") as tar:
        for relativo in nomes:
            caminho = _arquivo_do_manifest(raiz, relativo)
            if seg.arquivo_regular(caminho):
                tar.add(caminho, arcname=nome + "/" + relativo, recursive=False, filter=cabecalho_publico)
    with tempfile.TemporaryDirectory(prefix="laudo-validar-") as tmp:
        with tarfile.open(destino, "r:gz") as tar:
            _extrair_tar_seguro(tar, tmp)
        exigir_codigo(_achar_raiz_laudo(tmp), codigo_de_digest(digest))


def conferir_pacote_laudo(origem, permitir_trabalho=False):
    """Confere cada arquivo listado no manifest. Não grava nada."""
    try:
        raiz = seg.caminho_sem_link(os.path.abspath(origem))
    except OSError as exc:
        raise SystemExit("Pacote original recusado: " + str(exc)) from exc
    if not os.path.isdir(raiz):
        raise SystemExit("A pasta do laudo original não existe.")
    man_path = os.path.join(raiz, "manifest.json")
    if not seg.arquivo_regular(man_path):
        raise SystemExit("O pacote original não tem manifest.json.")
    bruto = seg.ler_regular(man_path)
    try:
        man = json.loads(bruto.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise SystemExit("O manifest.json original não é JSON UTF-8.") from None
    arquivos = man.get("arquivos") if isinstance(man, dict) else None
    if not isinstance(arquivos, list) or not arquivos:
        raise SystemExit("O manifest original não lista arquivos.")
    vistos = set()
    for item in arquivos:
        if not isinstance(item, dict):
            raise SystemExit("O manifest original tem um item inválido.")
        nome = item.get("nome")
        if not evidencia_permitida(nome):
            raise SystemExit("O manifest lista um membro não permitido: " + str(nome))
        caminho = _arquivo_do_manifest(raiz, nome)
        esperado = item.get("sha256")
        if not isinstance(esperado, str) or not re.fullmatch(r"[0-9a-f]{64}", esperado):
            raise SystemExit("O manifest original não tem SHA-256 de " + str(nome))
        if nome in vistos:
            raise SystemExit("O manifest original repete " + str(nome))
        vistos.add(nome)
        if not seg.arquivo_regular(caminho):
            raise SystemExit("O pacote original não confere: falta " + nome)
        digest, _dados = seg.sha256_arquivo(caminho)
        tamanho = item.get("bytes")
        if digest != esperado or (isinstance(tamanho, int) and not isinstance(tamanho, bool) and os.path.getsize(caminho) != tamanho):
            raise SystemExit("O pacote original não confere: " + nome)
    for obrigatorio in ("laudo.json", "telemetria.csv"):
        if obrigatorio not in vistos:
            raise SystemExit("O manifest original não inclui " + obrigatorio)
    if not permitir_trabalho:
        permitidos = vistos | {"manifest.json", "conferencia.txt"}
        diretorios = {os.path.dirname(nome) for nome in permitidos}
        diretorios |= {os.path.dirname(nome) for nome in diretorios}
        for pasta, dirs, arquivos_locais in os.walk(raiz, followlinks=False):
            for nome in dirs + arquivos_locais:
                caminho = os.path.join(pasta, nome)
                relativo = os.path.relpath(caminho, raiz).replace(os.sep, "/")
                if os.path.islink(caminho) or relativo not in permitidos | diretorios:
                    raise SystemExit("O pacote contém membro extra: " + relativo)
    return raiz, hashlib.sha256(bruto).hexdigest()


def exigir_codigo(raiz, codigo_informado):
    """Confere os arquivos do manifest e se o código anotado é o deste pacote."""
    _raiz, digest = conferir_pacote_laudo(raiz)
    esperado = codigo_de_digest(digest)
    informado = normalizar_codigo(codigo_informado)
    caminho = os.path.join(raiz, "conferencia.txt")
    if os.path.lexists(caminho):
        if not seg.arquivo_regular(caminho):
            raise SystemExit("conferencia.txt precisa ser um arquivo regular.")
        try:
            texto = seg.ler_regular(caminho).decode("utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise SystemExit("Não consegui ler conferencia.txt.") from exc
        campos = {}
        for linha in texto.splitlines():
            chave, sep, valor = linha.partition("=")
            if not sep or chave in campos:
                raise SystemExit("conferencia.txt corrompido.")
            campos[chave] = valor
        if campos.get("sha256_manifest") != digest or campos.get("codigo") != esperado:
            raise SystemExit("conferencia.txt corrompido: SHA-256 ou código não bate com o manifest.json.")
    if informado != esperado:
        raise SystemExit("O código de conferência não bate com este pacote.")
    return digest, esperado


LIMITE_PACOTE = 256 * 1024 * 1024
LIMITE_MEMBROS = 400


class PacoteAberto:
    def __init__(self, raiz, temporario):
        self.raiz = raiz
        self.temporario = temporario

    def fechar(self):
        if self.temporario and os.path.isdir(self.temporario):
            shutil.rmtree(self.temporario, ignore_errors=True)
            self.temporario = None


def _extrair_tar_seguro(tar, destino):
    membros = tar.getmembers()
    if not membros or len(membros) > LIMITE_MEMBROS:
        raise SystemExit("O pacote não tem a forma de um laudo.")
    total = 0
    vistos = set()
    for membro in membros:
        if membro.name in vistos:
            raise SystemExit("O pacote repete um membro.")
        vistos.add(membro.name)
        if seg.membro_tar_recusado(membro.name, membro.issym(), membro.islnk()):
            raise SystemExit("O pacote tem um caminho recusado.")
        if not (membro.isdir() or membro.isreg()):
            raise SystemExit("O pacote tem um tipo de arquivo recusado.")
        if membro.isreg():
            if membro.size < 0 or membro.size > LIMITE_PACOTE:
                raise SystemExit("O pacote é grande demais.")
            total += membro.size
            if total > LIMITE_PACOTE:
                raise SystemExit("O pacote é grande demais.")
    tar.extractall(destino, filter="data")


def _achar_raiz_laudo(tmp):
    achados = []
    for raiz, dirs, arquivos in os.walk(tmp, followlinks=False):
        dirs[:] = [nome for nome in dirs if not os.path.islink(os.path.join(raiz, nome))]
        if "manifest.json" in arquivos and "laudo.json" in arquivos:
            if os.path.islink(os.path.join(raiz, "manifest.json")):
                raise SystemExit("O pacote tem um link no lugar do manifest.")
            achados.append(raiz)
    if len(achados) != 1:
        raise SystemExit("O pacote precisa trazer uma única pasta de laudo.")
    return achados[0]


def abrir_pacote(origem):
    """Pasta do laudo, ou a pasta única dentro de um tar.gz. Feche depois."""
    if os.path.isdir(origem):
        if os.path.islink(origem):
            raise SystemExit("A pasta do laudo não pode ser um link.")
        return PacoteAberto(origem, None)
    if not seg.arquivo_regular(origem):
        raise SystemExit("Informe a pasta do laudo ou um arquivo tar.gz.")
    base = os.path.basename(origem).lower()
    if not (base.endswith(".tar.gz") or base.endswith(".tgz")):
        raise SystemExit("Informe a pasta do laudo ou um arquivo tar.gz.")
    if os.lstat(origem).st_size > LIMITE_PACOTE:
        raise SystemExit("O pacote é grande demais.")
    flags = os.O_RDONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(origem, flags)
    temporario = tempfile.mkdtemp(prefix="laudo-conferir-")
    os.chmod(temporario, 0o700)
    try:
        with os.fdopen(fd, "rb") as handle:
            if handle.read(2) != b"\x1f\x8b":
                raise SystemExit("O arquivo não é um tar.gz.")
            handle.seek(0)
            with tarfile.open(fileobj=handle, mode="r:gz") as tar:
                _extrair_tar_seguro(tar, temporario)
        raiz = _achar_raiz_laudo(temporario)
        for pasta, dirs, arquivos in os.walk(temporario):
            for nome in dirs + arquivos:
                caminho = os.path.join(pasta, nome)
                if not (_dentro_da_pasta(caminho, raiz) or _dentro_da_pasta(raiz, caminho)):
                    raise SystemExit("O pacote contém membro fora da pasta do laudo.")
        return PacoteAberto(raiz, temporario)
    except BaseException:
        shutil.rmtree(temporario, ignore_errors=True)
        raise


def conferir_comando(origem, codigo):
    aberto = abrir_pacote(origem)
    try:
        digest, esperado = exigir_codigo(aberto.raiz, codigo)
    finally:
        aberto.fechar()
    print("O pacote confere com o código anotado.")
    print("Código: " + esperado)
    print("SHA-256 do manifest.json: " + digest)
    print("Isto mostra que o pacote não mudou depois da anotação. Não é assinatura digital.")
    return 0


def _valor_csv(chave, texto):
    if texto is None:
        return None
    texto = str(texto).strip()
    if texto == "":
        return None
    if chave == "t_iso":
        return texto
    if re.fullmatch(r"-?\d+", texto):
        return int(texto)
    if re.fullmatch(r"-?(?:\d+\.\d*|\d*\.\d+)(?:[eE][+-]?\d+)?", texto):
        return float(texto)
    raise SystemExit("telemetria.csv tem valor que não é número na coluna " + chave)


def amostras_do_csv(data):
    try:
        texto = data.decode("utf-8")
    except UnicodeDecodeError:
        raise SystemExit("telemetria.csv não é UTF-8.") from None
    if texto.startswith("\ufeff"):
        raise SystemExit("telemetria.csv não pode começar com BOM.")
    leitor = csv.DictReader(io.StringIO(texto))
    if not leitor.fieldnames:
        raise SystemExit("telemetria.csv sem cabeçalho.")
    # Pacotes anteriores não tinham as duas medições de intensidade.
    opcionais = ("power_cap_w", "power_cap_default_w", "power_cap_max_w", "gpu_busy_percent")
    faltam = [
        coluna for coluna in CSV_FIELDS
        if coluna not in leitor.fieldnames and coluna not in opcionais
    ]
    if faltam:
        raise SystemExit("telemetria.csv sem colunas: " + ", ".join(faltam))
    linhas = []
    for bruta in leitor:
        if all(bruta.get(coluna) in (None, "") for coluna in CSV_FIELDS):
            continue
        linhas.append({coluna: _valor_csv(coluna, bruta.get(coluna)) for coluna in CSV_FIELDS})
    return linhas


def _laudo_aproveitavel(laudo):
    if not isinstance(laudo, dict):
        raise SystemExit("laudo.json precisa ser um objeto.")
    for chave in ("ident", "leitura", "clocks", "stress", "veredito", "meta"):
        if not isinstance(laudo.get(chave), dict):
            raise SystemExit("laudo.json sem " + chave + ".")
    if "geral" not in laudo["veredito"] or not isinstance(laudo["veredito"].get("criterios"), list):
        raise SystemExit("laudo.json sem veredito.")
    if not laudo["meta"].get("generated_at"):
        raise SystemExit("laudo.json sem data da medição.")


def _dentro_da_pasta(caminho, raiz):
    try:
        return os.path.commonpath([os.path.abspath(caminho), os.path.abspath(raiz)]) == os.path.abspath(raiz)
    except ValueError:
        return False


def _relatorio_com_fotos(laudo, fotos, amostras, digest_manifest):
    report = deepcopy(laudo)
    report = {k: v for k, v in report.items() if not str(k).startswith("_")}
    meta = dict(report.get("meta") or {})
    meta["anexado_em"] = datetime.now().astimezone().isoformat(timespec="seconds")
    meta["manifest_original_sha256"] = digest_manifest
    report["meta"] = meta
    report["fotos"] = [
        {k: foto.get(k) for k in ("papel", "nome", "sha256", "bytes", "arquivo")}
        for foto in fotos
    ]
    corpo = deepcopy(report)
    corpo["meta"].pop("audit_sha256", None)
    canonical = json.dumps(corpo, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
    report["meta"]["audit_sha256"] = sha256_bytes(canonical)
    report["_amostras"] = amostras
    report["_fotos_bin"] = [
        {"papel": foto.get("papel"), "nome": foto.get("nome"), "publico": foto.get("publico")}
        for foto in fotos
        if foto.get("publico")
    ]
    return report


def anexar_fotos(origem, pasta_fotos, saida, codigo=None):
    """Monta uma pasta nova com as fotos. Não mede de novo e não altera a origem."""
    if not codigo:
        raise SystemExit("--anexar-fotos exige --codigo anotado fora da máquina da medição.")
    aberto = abrir_pacote(origem)
    try:
        digest_manifest, _codigo = exigir_codigo(aberto.raiz, codigo)
        raiz = aberto.raiz
        try:
            laudo = json.loads(seg.ler_regular(os.path.join(raiz, "laudo.json")).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise SystemExit("laudo.json do pacote original não é JSON UTF-8.") from None
        _laudo_aproveitavel(laudo)
        csv_bytes = seg.ler_regular(os.path.join(raiz, "telemetria.csv"))
        amostras = amostras_do_csv(csv_bytes)
        fotos = collect_photos(pasta_fotos)
        if not fotos:
            raise SystemExit(
                "Não há foto para anexar. Use frente, verso, serial, caixa ou nota, em JPEG ou PNG."
            )
        saida_abs = os.path.abspath(saida)
        if _dentro_da_pasta(saida_abs, raiz):
            raise SystemExit("A pasta nova não pode ficar dentro do pacote original.")
        if os.path.lexists(saida_abs):
            return None
        out = garantir_pasta_nova(saida_abs)
        copy_photos(fotos, out)
        report = _relatorio_com_fotos(laudo, fotos, amostras, digest_manifest)
        return write_outputs(report, out, amostras, csv_bytes=csv_bytes)
    finally:
        aberto.fechar()


def _interromper_sinal(_sinal, _quadro):
    raise KeyboardInterrupt("medição interrompida")


def main(argv):
    signal.signal(signal.SIGTERM, _interromper_sinal)
    _stdout_utf8()
    parser = argparse.ArgumentParser(description="Gera o laudo MekLaudo de uma GPU AMD no Linux.")
    parser.add_argument("--bdf", help="BDF completo da AMD quando houver mais de uma placa")
    parser.add_argument("--saida", help="pasta nova dos arquivos gerados")
    parser.add_argument("--duracao-min", type=float, default=15, help="duração da carga, padrão 15")
    parser.add_argument("--sem-estresse", action="store_true")
    parser.add_argument("--preview-json", help="gera a prévia a partir do JSON de 10/11, sem ler hardware")
    parser.add_argument("--proveniencia", help="JSON com o que o vendedor declara")
    parser.add_argument("--fotos", help="pasta com frente, verso, serial, caixa e nota")
    parser.add_argument(
        "--anexar-fotos",
        help="pasta de um laudo já emitido; grava outro pacote com fotos, sem medir de novo",
    )
    parser.add_argument("--memtest-tar", help="tar.xz oficial do memtest_vulkan v0.5.0")
    parser.add_argument(
        "--conferir",
        help="pasta ou tar.gz de um laudo já emitido; confere os hashes e o código",
    )
    parser.add_argument(
        "--codigo",
        help="código XXXX-XXXX-XXXX anotado fora do computador da medição",
    )
    parser.add_argument("--verificar", action="store_true", help="roda os testes dos critérios e sai")
    parser.add_argument(
        "--autoteste-linux",
        action="store_true",
        help="confere o Ubuntu sem carregar a placa e sai",
    )
    args = parser.parse_args(argv)
    if args.bdf:
        os.environ["MEKLAUDO_BDF"] = args.bdf
    else:
        os.environ.pop("MEKLAUDO_BDF", None)
    if args.verificar:
        _self_check()
        return 0
    if args.autoteste_linux:
        if seg.e_root(_euid()):
            raise SystemExit("Rode como usuário normal. Este gerador recusa root.")
        return autoteste_linux(args.memtest_tar)
    if args.codigo and not (args.conferir or args.anexar_fotos):
        raise SystemExit("--codigo acompanha --conferir ou --anexar-fotos.")
    if args.conferir:
        if seg.e_root(_euid()):
            raise SystemExit("Rode como usuário normal. Este gerador recusa root.")
        if any((
            args.anexar_fotos,
            args.preview_json,
            args.proveniencia,
            args.fotos,
            args.sem_estresse,
            args.memtest_tar,
            args.saida,
        )):
            raise SystemExit(
                "--conferir só confere o pacote e o código. Não mede e não gera outro laudo."
            )
        if not args.codigo:
            raise SystemExit(
                "Informe --codigo XXXX-XXXX-XXXX, anotado fora do computador da medição."
            )
        return conferir_comando(args.conferir, args.codigo)
    if args.anexar_fotos:
        if seg.e_root(_euid()):
            raise SystemExit("Rode como usuário normal. Este gerador recusa root.")
        if not args.fotos:
            raise SystemExit("Informe --fotos com a pasta das fotos. Sem isso não há o que anexar.")
        if args.preview_json:
            raise SystemExit("--anexar-fotos não usa --preview-json e não mede a placa de novo.")
        if args.proveniencia:
            raise SystemExit(
                "--anexar-fotos mantém a procedência gravada no laudo. Não passe --proveniencia."
            )
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        saida = args.saida or os.path.join(
            os.path.expanduser("~"), "laudos-meklaudo", stamp + "-fotos"
        )
        paths = anexar_fotos(args.anexar_fotos, args.fotos, saida, codigo=args.codigo)
        if paths is None:
            print("As fotos não são anexadas. Pendências:")
            print("- a pasta de saída já existe; escolha uma pasta nova")
            return 2
        if args.codigo:
            print("O código anotado confere com o pacote original.")
        print(f"[OK] HTML: {paths['html']}")
        print(f"[OK] vitrine: {paths['vitrine']}")
        print(f"[OK] manifest: {paths['manifest']}")
        mostrar_codigo(paths["manifest_sha256"], paths["codigo"])
        return 0
    if seg.e_root(_euid()):
        raise SystemExit("Rode como usuário normal. Este gerador recusa root.")
    if args.duracao_min <= 0:
        raise SystemExit("--duracao-min precisa ser maior que zero")
    proveniencia, prov_path = load_provenance(args.proveniencia)
    fotos = collect_photos(args.fotos)
    if args.preview_json:
        if not args.saida:
            raise SystemExit(
                "Informe --saida com uma pasta que ainda não existe. Não regrave exemplo/."
            )
        if os.path.lexists(args.saida):
            print("A prévia não começa. Pendências:")
            print("- a pasta de saída já existe; escolha uma pasta nova")
            return 2
        legacy = import_legacy(args.preview_json)
        out_dir = garantir_pasta_nova(args.saida)
        evidencia = seg.ler_regular(args.preview_json)
        seg.escrever_exclusivo(
            os.path.join(out_dir, "evidencia-10-11.json"),
            evidencia,
            texto=False,
        )
        copy_photos(fotos, out_dir)
        leitura = legacy["leitura"]
        leitura_row = {
            "t_iso": (legacy["meta_antiga"].get("generated_at_iso") or ""),
            "t_s": 0,
            "temp_edge_c": leitura.get("temp_edge_c"),
            "temp_junction_c": leitura.get("temp_junction_c"),
            "temp_mem_c": leitura.get("temp_mem_c"),
            "power_avg_w": leitura.get("power_avg_w"),
            "fan_rpm": leitura.get("fan_rpm"),
            "fan_pwm": leitura.get("fan_pwm"),
            "sclk_mhz": None,
            "mclk_mhz": None,
            "sclk_hwmon_mhz": leitura.get("sclk_hwmon_mhz"),
            "mclk_hwmon_mhz": leitura.get("mclk_hwmon_mhz"),
        }
        report = build_report(
            legacy["ident"],
            leitura,
            legacy["clocks"],
            legacy["stress"],
            legacy["log"],
            proveniencia,
            fotos,
            legacy["contexto"],
            True,
            {
                "os_kernel": legacy["meta_antiga"].get("os_kernel"),
                "fonte_previa": legacy["legacy_path"],
                "fonte_previa_sha256": legacy["legacy_sha256"],
                "proveniencia_arquivo": prov_path,
            },
        )
        paths = write_outputs(report, out_dir, [leitura_row], extras=("evidencia-10-11.json",))
        assert_preview_files(out_dir)
        print(f"[OK] HTML: {paths['html']}")
        print(f"[OK] vitrine: {paths['vitrine']}")
        print(f"[OK] JSON: {paths['json']}")
        print(f"[OK] manifest: {paths['manifest']}")
        mostrar_codigo(paths["manifest_sha256"], paths["codigo"])
        return 0

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    out_dir = args.saida or os.path.join(os.path.expanduser("~"), "laudos-meklaudo", stamp)
    placa_ok = False
    junction = None
    placa_erro = None
    try:
        card = find_amdgpu_card()
        placa_ok = True
        row, _temps, _power, _clocks = snapshot(card["dev_path"])
        junction = row.get("temp_junction_c")
    except Exception as exc:
        placa_erro = str(exc)
    ferramentas = [nome for nome in ("glmark2-drm", "vkmark") if which(nome)]
    memtest_ok = False
    memtest_det = None
    if args.memtest_tar:
        memtest_ok, memtest_det = seg.conferir_memtest_tar(args.memtest_tar)
    faltas = seg.pendencias_carga(
        False,
        placa_ok,
        junction,
        ferramentas,
        memtest_ok,
        os.path.lexists(out_dir),
        args.sem_estresse,
    )
    if placa_erro:
        faltas.append(placa_erro)
    if args.memtest_tar and not memtest_ok and memtest_det and memtest_det not in faltas:
        faltas.append(memtest_det)
    if not args.sem_estresse:
        ajuda_vk, dri_ok, conectores, sem_console = situacao_3d()
        for item in seg.pendencias_backend(
            "vkmark" in ferramentas,
            ajuda_vk,
            "glmark2-drm" in ferramentas,
            dri_ok,
            conectores,
            sem_console,
        ):
            if item not in faltas:
                faltas.append(item)
    if faltas:
        print("A carga não começa. Pendências:")
        for item in faltas:
            print("- " + item)
        return 2
    out_dir = garantir_pasta_nova(out_dir)
    copy_photos(fotos, out_dir)
    ident, leitura, clocks, stress, log_info = collect_live(
        args.duracao_min * 60.0,
        args.sem_estresse,
        out_dir,
        args.memtest_tar,
    )
    report = build_report(
        ident,
        leitura,
        clocks,
        stress,
        log_info,
        proveniencia,
        fotos,
        None,
        False,
        {"proveniencia_arquivo": prov_path},
    )
    rows = stress.get("amostras") or []
    if not rows:
        rows = [{
            "t_iso": report["meta"]["generated_at"],
            "t_s": 0,
            **{k: leitura.get(k) for k in CSV_FIELDS if k in leitura},
        }]
    paths = write_outputs(report, out_dir, rows)
    if not args.sem_estresse and stress.get("bloqueado"):
        print("A carga não começa: " + str(stress.get("motivo") or ""))
        print(f"Laudo parcial, sem carga: {paths['html']}")
        mostrar_codigo(paths["manifest_sha256"], paths["codigo"])
        return 2
    print(f"[OK] veredito: {report['veredito']['geral']}")
    print(f"[OK] HTML: {paths['html']}")
    print(f"[OK] vitrine: {paths['vitrine']}")
    print(f"[OK] manifest: {paths['manifest']}")
    mostrar_codigo(paths["manifest_sha256"], paths["codigo"])
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except BrokenPipeError:
        raise SystemExit(0)
