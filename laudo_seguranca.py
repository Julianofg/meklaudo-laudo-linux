"""Regras testáveis do laudo: térmica, processos, VRAM, log e arquivos."""

from __future__ import annotations

import hashlib
import io
import math
import os
import signal
import stat
import subprocess
import sys
import tarfile
import tempfile
import time

LIMITE_JUNCTION = 105
LEITURAS_CORTE = 5
PRAZO_CORTE_S = 5.0
COBERTURA_MIN = 0.90
JANELA_MIN = 0.90
DURACAO_MIN_S = 900.0
JANELA_PROGRESSO_S = 60.0

MEMTEST_VERSAO = "v0.5.0"
MEMTEST_TAR_NOME = "memtest_vulkan-v0.5.0_DesktopLinux_X86_64.tar.xz"
# Digest publicado pelo GitHub no asset do release v0.5.0 (não é um hash local solto).
MEMTEST_TAR_SHA256 = "0e058c28b9d0d6eb04f5edeebce73e8106f88c4ea307d46e98c715da61117d52"

SOFTWARE = ("llvmpipe", "lavapipe", "softpipe", "swrast", "swiftshader")
FOTOS_PUBLICAS = ("frente", "verso", "caixa")
SERIAL_AUSENTE = "não informado pela placa — anote o serial da etiqueta"


def serial_publico(serial):
    """Serial completo pertence ao laudo privado; a vitrine mostra só o sufixo.

    Fotos da etiqueta continuam fora da vitrine, pois podem revelar o restante.
    """
    return "•••• " + str(serial)[-4:] if serial else SERIAL_AUSENTE


def placa_confirmada(vendor, device, driver):
    return (
        (vendor or "").lower() == "0x1002"
        and bool(device)
        and driver == "amdgpu"
    )


def numero_finito(valor):
    if isinstance(valor, bool) or not isinstance(valor, (int, float)):
        return False
    return math.isfinite(valor)


def pode_iniciar_carga(junction, limite=LIMITE_JUNCTION):
    if not numero_finito(junction):
        return False, "junction ausente ou ilegível — a carga não inicia"
    if junction >= limite:
        return False, "junction já está no teto de segurança ou mais — a carga não inicia"
    return True, ""


def novo_estado_termico():
    return {
        "quente": 0,
        "corte": False,
        "abortar": False,
        "motivo": None,
        "inicio_quente": None,
    }


def aplicar_leitura(estado, junction, agora, limite=LIMITE_JUNCTION):
    if estado["corte"] or estado["abortar"]:
        return estado
    if not numero_finito(junction):
        estado["abortar"] = True
        estado["motivo"] = "sensor de junction sumiu ou a coleta falhou"
        return estado
    if junction >= limite:
        estado["quente"] += 1
        if estado["inicio_quente"] is None:
            estado["inicio_quente"] = agora
        decorrido = agora - estado["inicio_quente"]
        if estado["quente"] >= LEITURAS_CORTE or decorrido >= PRAZO_CORTE_S:
            estado["corte"] = True
            estado["motivo"] = f"junction ≥ {limite} °C por 5 leituras ou 5 s (relógio monotônico)"
    else:
        estado["quente"] = 0
        estado["inicio_quente"] = None
    return estado


def janela_valida(pedida_s, sob_carga_s, cobertura):
    if not isinstance(pedida_s, (int, float)) or pedida_s < DURACAO_MIN_S:
        return False
    if not isinstance(sob_carga_s, (int, float)) or not isinstance(cobertura, (int, float)):
        return False
    return (numero_finito(sob_carga_s) and numero_finito(cobertura)
            and sob_carga_s >= JANELA_MIN * max(pedida_s, DURACAO_MIN_S)
            and cobertura >= COBERTURA_MIN)


def cobertura_sensores(amostras):
    if not amostras:
        return 0.0
    ok = 0
    for amostra in amostras:
        edge = amostra.get("temp_edge_c")
        junction = amostra.get("temp_junction_c")
        if numero_finito(edge) and numero_finito(junction):
            ok += 1
    return ok / len(amostras)


def plano_encerramento(quantidade, sinal="INT"):
    """Todos os sinais de parada vêm antes da espera, e o SIGKILL também."""
    return (
        [(sinal, i) for i in range(quantidade)]
        + [("ESPERAR", None)]
        + [("KILL", i) for i in range(quantidade)]
        + [("CONFIRMAR", None)]
    )


def _enviar(grupo, fase):
    if grupo.proc.poll() is None:
        grupo.sinais_supervisor = getattr(grupo, "sinais_supervisor", []) + [{"INT": 2, "TERM": 15, "KILL": 9}[fase]]
    if os.name != "nt" and getattr(grupo, "pgid", None) is not None:
        sinais = {"INT": signal.SIGINT, "TERM": signal.SIGTERM, "KILL": signal.SIGKILL}
        try:
            os.killpg(grupo.pgid, sinais[fase])
        except ProcessLookupError:
            pass
        return
    if grupo.proc.poll() is not None:
        return
    if fase == "KILL":
        grupo.proc.kill()
    else:
        grupo.proc.terminate()


def vida_apos_reap(filho_saiu, grupo_responde_depois):
    """Zumbi não conta como vivo. Depois do wait, só descendentes reais mantêm o grupo."""
    if not filho_saiu:
        return True
    return bool(grupo_responde_depois)


def _grupo_tem_membro(pgid):
    try:
        os.killpg(pgid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def grupo_vivo(grupo):
    """Recolhe o filho direto antes de sondar o grupo. No Linux, killpg(0) ainda
    acerta um zumbi e faria a autoverificação achar que o processo segue vivo."""
    if os.name == "nt" or getattr(grupo, "pgid", None) is None:
        return grupo.proc.poll() is None
    filho_saiu = grupo.proc.poll() is not None
    if not filho_saiu:
        return vida_apos_reap(False, False)
    try:
        grupo.proc.wait(timeout=0)
    except Exception:
        pass
    return vida_apos_reap(True, _grupo_tem_membro(grupo.pgid))


class GrupoProc:
    def __init__(self, proc):
        self.proc = proc
        self.pgid = None
        if os.name != "nt":
            try:
                self.pgid = os.getpgid(proc.pid)
            except OSError:
                self.pgid = proc.pid


def encerrar_grupos(grupos, prazo_s=2.0, sinal="INT"):
    grupos = [g for g in grupos if g is not None]
    for grupo in grupos:
        _enviar(grupo, sinal)
    limite = time.monotonic() + prazo_s
    while time.monotonic() < limite:
        if not any(grupo_vivo(g) for g in grupos):
            break
        time.sleep(0.05)
    for grupo in grupos:
        if grupo_vivo(grupo):
            _enviar(grupo, "KILL")
    limite = time.monotonic() + prazo_s
    while time.monotonic() < limite:
        if not any(grupo_vivo(g) for g in grupos):
            break
        time.sleep(0.05)
    if any(grupo_vivo(g) for g in grupos):
        raise RuntimeError("processo ainda vivo depois do SIGKILL")
    for grupo in grupos:
        try:
            grupo.proc.wait(timeout=1)
        except Exception:
            pass


def spawn_sleep_teste():
    """Processo inofensivo no próprio grupo. No Linux só avisa pronto depois que o filho existe."""
    fd, marca = tempfile.mkstemp(prefix="mek-prova-")
    os.close(fd)
    try:
        os.unlink(marca)
    except OSError:
        pass
    if os.name == "nt":
        codigo = (
            "import sys\n"
            "open(sys.argv[1], 'w', encoding='utf-8').write('pronto\\n')\n"
            "import time\n"
            "time.sleep(60)\n"
        )
    else:
        codigo = (
            "import os, sys, time\n"
            "marca = sys.argv[1]\n"
            "pid = os.fork()\n"
            "if pid == 0:\n"
            "    time.sleep(120)\n"
            "    os._exit(0)\n"
            "for _ in range(100):\n"
            "    try:\n"
            "        os.kill(pid, 0)\n"
            "        break\n"
            "    except OSError:\n"
            "        time.sleep(0.02)\n"
            "else:\n"
            "    os._exit(1)\n"
            "with open(marca, 'w', encoding='utf-8') as handle:\n"
            "    handle.write('pronto\\n')\n"
            "time.sleep(120)\n"
        )
    cmd = [sys.executable, "-c", codigo, marca]
    kwargs = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    proc = subprocess.Popen(cmd, **kwargs)
    proc._mek_marca = marca
    return proc


def _esperar_marca(path, prazo_s=3.0):
    limite = time.monotonic() + prazo_s
    while time.monotonic() < limite:
        try:
            with open(path, "r", encoding="utf-8") as handle:
                if handle.read().strip() == "pronto":
                    return True
        except OSError:
            pass
        time.sleep(0.02)
    return False


def _limpar_marca(proc):
    path = getattr(proc, "_mek_marca", None)
    if not path:
        return
    try:
        os.unlink(path)
    except OSError:
        pass


def provar_encerramento():
    """Espera o grupo ficar pronto, manda SIGTERM e depois SIGKILL, e só segue se saiu."""
    proc = spawn_sleep_teste()
    grupo = GrupoProc(proc)
    try:
        if not _esperar_marca(getattr(proc, "_mek_marca", ""), 3.0):
            try:
                encerrar_grupos([grupo], sinal="TERM")
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
            raise RuntimeError(
                "o processo de teste não ficou pronto — a carga na GPU não começa"
            )
        try:
            encerrar_grupos([grupo], sinal="TERM")
        except Exception as exc:
            try:
                proc.kill()
            except Exception:
                pass
            raise RuntimeError("não consegui encerrar o processo de teste: " + str(exc)) from exc
        if grupo_vivo(grupo) or proc.poll() is None:
            try:
                proc.kill()
            except Exception:
                pass
            raise RuntimeError("o sleep de teste continuou vivo — a carga na GPU não começa")
    finally:
        _limpar_marca(proc)


def limites_janelas(pedida_s, janela_s=JANELA_PROGRESSO_S):
    """Janelas de 60 s. Um resto menor que 30 s fica na janela anterior."""
    if not numero_finito(pedida_s) or pedida_s <= 0:
        return []
    if not numero_finito(janela_s) or janela_s < 30 or janela_s > 60:
        janela_s = JANELA_PROGRESSO_S
    limites = []
    inicio = 0.0
    while inicio < pedida_s - 1e-9:
        fim = min(inicio + janela_s, pedida_s)
        if pedida_s - fim < 30 and fim < pedida_s:
            fim = pedida_s
        limites.append((inicio, fim))
        inicio = fim
    return limites


def registrar_avanco(anterior, tamanho, instante, marcas):
    """O primeiro tamanho é a base. Só um tamanho maior, depois, conta como avanço."""
    if isinstance(tamanho, bool) or not isinstance(tamanho, int):
        return anterior
    if not numero_finito(instante):
        return anterior
    if anterior is None:
        return tamanho
    if tamanho > anterior:
        marcas.append(instante)
        return tamanho
    return anterior


def fracao_avanco(marcas, pedida_s, janela_s=JANELA_PROGRESSO_S):
    """Fração das janelas em que o registro cresceu. Um único instante não cobre 90%."""
    if isinstance(marcas, bool) or marcas is None:
        return 0.0
    limites = limites_janelas(pedida_s, janela_s)
    if not limites:
        return 0.0
    ok = 0
    for inicio, fim in limites:
        if any(
            isinstance(t, (int, float))
            and not isinstance(t, bool)
            and inicio < t <= fim
            for t in marcas
        ):
            ok += 1
    return ok / len(limites)


def classificar_janela_3d(pedida_s, vivo_s, progresso, codigo, reset_gpu=False, sinais_supervisor=()):
    """A ferramenta 3D tem de viver e avançar em cada janela de 60 s, por 90% do tempo.
    Um único avanço não valida. Parou de progredir: inconclusivo. Sem avanço nenhum,
    ainda viva: travamento, reprovado. GPU reset reprova."""
    if reset_gpu:
        return "reprovado"
    if not numero_finito(pedida_s) or pedida_s <= 0 or not numero_finito(vivo_s):
        return "inconclusivo"
    fracao = fracao_avanco(progresso, pedida_s)
    if vivo_s >= JANELA_MIN * pedida_s and fracao == 0:
        return "reprovado"
    if vivo_s < JANELA_MIN * pedida_s or fracao + 1e-12 < JANELA_MIN:
        return "inconclusivo"
    if pedida_s < DURACAO_MIN_S:
        return "inconclusivo"
    if not isinstance(codigo, int) or isinstance(codigo, bool):
        return "inconclusivo"
    if codigo != 0 and not ((-codigo if codigo < 0 else 2 if codigo == 130 else None) in sinais_supervisor):
        return "inconclusivo"
    return "sustentou"


def vigiar(
    ler,
    grupos,
    duracao_s,
    intervalo=1.0,
    grupo_3d=None,
    medir_progresso=None,
    grupo_vram=None,
    religar_3d=None,
    vida_min_religar=5.0,
    limite_junction=LIMITE_JUNCTION,
    validar_rodada=None,
):
    """Se a ferramenta 3D sair antes do prazo, religar_3d pode subir outra.

    O memtest segue na mesma janela. Corte térmico e sensor ausente não religam.
    No máximo 3 reprises, e só se a rodada viveu o bastante para não ser um crash curto.
    """
    estado = novo_estado_termico()
    inicio = time.monotonic()
    prazo = inicio + duracao_s
    amostras = []
    sob_carga = 0.0
    sob_3d = 0.0
    sob_vram = 0.0
    tamanho_base = None
    marcas = []
    ultimo = inicio
    nasceu = inicio
    relancamentos = 0
    rodadas = []
    registrados = set()
    falha_3d = False

    def registrar(grupo, fim):
        codigo = grupo.proc.poll()
        normal = codigo == 0 and validar_rodada is not None and validar_rodada(grupo)
        sinal = -codigo if isinstance(codigo, int) and codigo < 0 else 2 if codigo == 130 else None
        supervisionado = sinal is not None and sinal in getattr(grupo, "sinais_supervisor", ())
        causa = "normal com Score" if normal else "supervisor" if supervisionado else "inesperada"
        rodadas.append({"inicio_s": nasceu - inicio, "fim_s": fim - inicio, "codigo": codigo, "causa": causa})
        registrados.add(id(grupo))
        return normal or supervisionado

    try:
        while True:
            agora = time.monotonic()
            if agora >= prazo:
                break
            try:
                pacote = ler()
            except Exception:
                estado["abortar"] = True
                estado["motivo"] = "coleta do sensor falhou"
                break
            if isinstance(pacote, dict):
                junction = pacote.get("temp_junction_c")
                amostra = dict(pacote)
            else:
                junction = pacote
                amostra = {"temp_junction_c": junction}
            amostra["t_s"] = round(agora - inicio, 2)
            aplicar_leitura(estado, junction, agora, limite_junction)
            amostras.append(amostra)
            delta = max(0.0, agora - ultimo)
            if numero_finito(junction):
                if grupo_3d is not None:
                    if grupo_vivo(grupo_3d):
                        sob_3d += delta
                        if medir_progresso is not None:
                            try:
                                tamanho = medir_progresso()
                            except Exception:
                                tamanho = None
                            tamanho_base = registrar_avanco(
                                tamanho_base, tamanho, agora - inicio, marcas
                            )
                else:
                    vivo = any(grupo_vivo(g) for g in grupos) if grupos else True
                    if vivo:
                        sob_carga += delta
                if grupo_vram is not None and grupo_vivo(grupo_vram):
                    sob_vram += delta
            ultimo = agora
            if estado["corte"] or estado["abortar"]:
                break
            referencia = grupo_3d if grupo_3d is not None else None
            if referencia is not None and not grupo_vivo(referencia) and (agora - inicio) > 3:
                normal = registrar(referencia, agora)
                if not normal or referencia.proc.poll() != 0:
                    falha_3d = True
                    break
                novo = None
                if (
                    religar_3d is not None
                    and not estado["corte"]
                    and not estado["abortar"]
                    and relancamentos < 3
                    and (agora - nasceu) >= vida_min_religar
                    and (prazo - agora) > 2
                ):
                    try:
                        novo = religar_3d()
                    except Exception:
                        novo = None
                if novo is not None:
                    if grupo_3d in grupos:
                        grupos[grupos.index(grupo_3d)] = novo
                    else:
                        grupos.append(novo)
                    grupo_3d = novo
                    nasceu = time.monotonic()
                    relancamentos += 1
                    ultimo = nasceu
                    continue
                break
            if referencia is None and grupos and not any(grupo_vivo(g) for g in grupos) and (agora - inicio) > 3:
                break
            falta = prazo - time.monotonic()
            if falta <= 0:
                break
            time.sleep(min(intervalo, falta))
    finally:
        encerrar_grupos(grupos)
    if grupo_3d is not None and id(grupo_3d) not in registrados:
        falha_3d |= not registrar(grupo_3d, time.monotonic())
    estado["rodadas_3d"] = rodadas
    estado["falha_3d"] = falha_3d
    estado["sob_3d"] = sob_3d
    estado["sob_vram"] = sob_vram
    estado["marcas_3d"] = marcas
    estado["progresso_3d"] = fracao_avanco(marcas, duracao_s) + 1e-12 >= JANELA_MIN
    if grupo_3d is None:
        return estado, amostras, sob_carga
    return estado, amostras, sob_3d


def partir_bdf(bdf):
    partes = (bdf or "").split(":")
    if len(partes) < 3 or "." not in partes[2]:
        return None
    try:
        bus = int(partes[1], 16)
        dev, func = partes[2].split(".")
        return bus, int(dev, 16), int(func, 16)
    except ValueError:
        return None


def analisar_kernel_texto(texto, bdf):
    import re

    ring = 0
    reset = 0
    linhas = []
    vistos = set()
    for line in (texto or "").splitlines():
        chave = line.strip()
        if not chave or chave in vistos:
            continue
        if "amdgpu" not in chave.lower():
            continue
        bdfs = re.findall(r"[0-9a-fA-F]{4}:[0-9a-fA-F]{2}:[0-9a-fA-F]{2}\.[0-7]", line)
        if bdfs and (bdf or "").lower() not in [item.lower() for item in bdfs]:
            continue
        hit_ring = re.search(r"ring\s+\S+\s+timeout", line, re.I)
        hit_reset = re.search(r"GPU reset", line, re.I)
        if not hit_ring and not hit_reset:
            continue
        vistos.add(chave)
        if hit_ring:
            ring += 1
        if hit_reset:
            reset += 1
        if len(linhas) < 8:
            linhas.append(chave[:240])
    return {"ring_timeout": ring, "gpu_reset": reset, "linhas": linhas, "vistos": vistos}


def kernel_tem_linhas(texto):
    for linha in (texto or "").splitlines():
        limpo = linha.strip()
        if limpo and limpo != "-- No entries --":
            return True
    return False


def resumo_kernel(leituras, bdf, completo):
    """Resumo informativo; não altera os contadores que decidem o veredito."""
    import re
    from datetime import datetime

    inicio = None
    grupos = {}
    vistos = set()
    for leitura in leituras:
        for linha in (leitura.get("texto") or "").splitlines():
            linha = linha.strip()
            if not linha:
                continue
            data = linha.split()[0]
            try:
                instante = datetime.fromisoformat(data)
                if "T" not in data:
                    raise ValueError("sem horário")
                chave_data = instante.timestamp()
            except ValueError:
                data, chave_data = None, None
            if data and leitura.get("ok") and not leitura.get("truncado"):
                if inicio is None or chave_data < inicio[0]:
                    inicio = (chave_data, data)
            if linha in vistos or "amdgpu" not in linha.lower():
                continue
            bdfs = re.findall(r"[0-9a-fA-F]{4}:[0-9a-fA-F]{2}:[0-9a-fA-F]{2}\.[0-7]", linha)
            if bdfs and (bdf or "").lower() not in [item.lower() for item in bdfs]:
                continue
            if re.search(r"ring\s+\S+\s+timeout", linha, re.I):
                tipo = "ring timeout"
            elif re.search(r"GPU reset", linha, re.I):
                tipo = "GPU reset"
            elif re.search(r"\berror\b|\bfault\b|\bfailed\b", linha, re.I):
                tipo = "Outros erros amdgpu"
            else:
                continue
            vistos.add(linha)
            grupos.setdefault(tipo, []).append((chave_data, data))
    por_tipo = []
    for tipo, datas in sorted(grupos.items()):
        conhecidas = sorted(item for item in datas if item[0] is not None)
        por_tipo.append({
            "tipo": tipo, "quantidade": len(datas),
            "primeira": conhecidas[0][1] if conhecidas else None,
            "ultima": conhecidas[-1][1] if conhecidas else None,
        })
    return {
        "total": len(vistos) if completo or vistos else None,
        "inicio_registro": inicio[1] if inicio else None,
        "por_tipo": por_tipo,
    }


def juntar_kernel(leituras, bdf):
    """leituras: lista de {ok, texto, fonte, truncado}. Não apaga incidente já visto."""
    vistos = set()
    ring = 0
    reset = 0
    linhas = []
    fontes = []
    completo = True
    for leitura in leituras:
        if not leitura.get("ok") or leitura.get("truncado"):
            completo = False
        elif not kernel_tem_linhas(leitura.get("texto")) and not leitura.get("janela"):
            completo = False
        if leitura.get("fonte"):
            fontes.append(leitura["fonte"])
        achado = analisar_kernel_texto(leitura.get("texto") or "", bdf)
        for linha in achado["vistos"]:
            if linha in vistos:
                continue
            vistos.add(linha)
        # Reconta a união para não duplicar a mesma linha nas duas leituras.
    uniao = analisar_kernel_texto("\n".join(vistos), bdf)
    ring = uniao["ring_timeout"]
    reset = uniao["gpu_reset"]
    linhas = uniao["linhas"]
    tem_incidente = ring > 0 or reset > 0
    resumo = resumo_kernel(leituras, bdf, completo)
    if not any(item.get("ok") for item in leituras) and not tem_incidente:
        return {
            **resumo,
            "readable": False,
            "incompleto": True,
            "fonte": None,
            "ring_timeout": None,
            "gpu_reset": None,
            "linhas": [],
            "erro": "journal do boot inacessível",
        }
    return {
        **resumo,
        "readable": True if (completo or tem_incidente) else False,
        "incompleto": not completo,
        "fonte": " + ".join(fontes) or None,
        "ring_timeout": ring if (completo or tem_incidente) else None,
        "gpu_reset": reset if (completo or tem_incidente) else None,
        "linhas": linhas,
        "erro": None if completo or tem_incidente else "coleta do kernel incompleta",
    }


# O memtest_vulkan v0.5.0 termina com _exit(APP_STATUS). O bit 0b01000000 é a
# assinatura. RUNTIME_ERRORS (0b00010) e RUNTIME_ABORT (0b00100) são falha.
# 72 = assinatura + handler gracioso: o Ctrl+C limpo do processo interativo.
ASSINATURA_MEMTEST = 0b01000000
MASCARA_ASSINATURA_MEMTEST = 0b11100000
FALHA_MEMTEST = 0b00000110


def codigo_memtest_limpa(codigo):
    if codigo in (0, -2, 130):
        return True
    if isinstance(codigo, bool) or not isinstance(codigo, int):
        return False
    if codigo < 0 or codigo > 255:
        return False
    if (codigo & MASCARA_ASSINATURA_MEMTEST) != ASSINATURA_MEMTEST:
        return False
    if codigo & FALHA_MEMTEST:
        return False
    return True


def parse_vram_log(log_text, bdf, codigo_saida, started, cobriu_janela=True, device_id=None):
    import re

    resultado = {
        "erros": None,
        "dispositivo_ok": False,
        "passou": False,
        "codigo_saida": codigo_saida,
        "nota": "",
    }
    if not started:
        resultado["nota"] = "memtest_vulkan não chegou a rodar"
        return resultado
    if not log_text:
        resultado["nota"] = "log do memtest_vulkan vazio — erros não contados como zero"
        return resultado
    if "v0.5.0" not in log_text:
        resultado["nota"] = "log sem memtest_vulkan v0.5.0 — resultado inconclusivo"
        return resultado
    testes = re.findall(
        r"(?:Testing|Standard 5-minute test of)\s+\d+:\s+Bus=0x([0-9A-Fa-f]+):([0-9A-Fa-f]+)\s+DevId=0x([0-9A-Fa-f]+)(.*)",
        log_text,
    )
    partes = partir_bdf(bdf)
    if not testes or partes is None:
        resultado["nota"] = "não deu para ligar o teste de VRAM ao BDF da placa selecionada"
        return resultado
    bus_s, dev_s, devid, resto = testes[-1]
    software = any(nome in resto.lower() for nome in SOFTWARE)
    bus, dev, _func = partes
    if _func != 0 or int(bdf.split(":")[0], 16) != 0:
        resultado["nota"] = "memtest não informa domínio/função: este BDF não pode ser confirmado"
        return resultado
    dispositivo_ok = (
        not software
        and device_id is not None and int(devid, 16) == int(device_id, 16)
        and int(bus_s, 16) == bus
        and int(dev_s, 16) == dev
    )
    erros = [int(n, 0) for n in re.findall(r"total errors\s+(0x[0-9A-Fa-f]+|\d+)", log_text, re.I)]
    if software or not dispositivo_ok:
        resultado["nota"] = (
            "memtest_vulkan não testou a placa selecionada neste BDF "
            "(llvmpipe ou outro dispositivo)"
        )
        return resultado
    if any(n > 0 for n in erros):
        resultado["erros"] = max(erros)
        resultado["dispositivo_ok"] = True
        resultado["passou"] = False
        resultado["nota"] = "memtest_vulkan registrou erros de VRAM"
        return resultado
    passou = re.search(r"no any errors, testing PASSed|Standard 5-minute test PASSed", log_text) is not None
    codigo_ok = codigo_memtest_limpa(codigo_saida)
    if passou and codigo_ok and not cobriu_janela:
        resultado["dispositivo_ok"] = True
        resultado["nota"] = "o PASS do memtest não cobre 90% da janela pedida"
        return resultado
    if passou and codigo_ok:
        resultado["erros"] = 0
        resultado["dispositivo_ok"] = True
        resultado["passou"] = True
        resultado["nota"] = "memtest_vulkan v0.5.0 na placa selecionada, sem erros na janela, código " + str(codigo_saida)
        return resultado
    resultado["dispositivo_ok"] = True
    resultado["nota"] = "VRAM ambígua (falta o resumo PASSed ou o código de saída não fecha)"
    return resultado


def _linha_de_menu(linha):
    import re
    return re.search(r"(?i)\b(device|gpu)\s+\d+\s*:", linha) is not None


def render_eh_software(log_text):
    """Menu que só lista llvmpipe não é a placa escolhida."""
    uteis = [ln for ln in (log_text or "").splitlines() if not _linha_de_menu(ln)]
    baixo = "\n".join(uteis).lower()
    return any(nome in baixo for nome in SOFTWARE)


def nomes_vulkan_confirmados(texto, bdf, device_id):
    """Liga nome Vulkan a vendor/device e endereço PCI completo, sem inferir SKU."""
    import re
    if not bdf or not device_id:
        return []
    try:
        dominio, bus, devfunc = bdf.split(":")
        dev, func = devfunc.split(".")
        esperado = [int(x, 16) for x in (dominio, bus, dev, func)]
    except ValueError:
        return []
    nomes = []
    todos_nomes = re.findall(r"(?m)^\s*deviceName\s*=\s*(.+)$", texto or "")
    for bloco in (texto or "").split("VkPhysicalDeviceProperties:")[1:]:
        def campo(nome):
            hit = re.search(r"(?m)^\s*" + nome + r"\s*=\s*(.+)$", bloco)
            return hit.group(1).strip() if hit else None
        try:
            pci = [int(campo(c), 0) for c in ("pciDomain", "pciBus", "pciDevice", "pciFunction")]
            if int(campo("vendorID"), 0) == 0x1002 and int(campo("deviceID"), 0) == int(device_id, 16) and pci == esperado:
                if campo("deviceName"):
                    nomes.append(campo("deviceName"))
        except (ValueError, TypeError):
            continue
    return [nome for nome in nomes if todos_nomes.count(nome) == 1]


def render_confirma_placa(log_text, bdf, device_id=None, nomes_vulkan=()):
    if not log_text or render_eh_software(log_text):
        return False
    uteis = [ln for ln in log_text.splitlines() if not _linha_de_menu(ln)]
    baixo = "\n".join(uteis).lower()
    import re
    if not device_id or not bdf:
        return False
    # O nome só vale se vulkaninfo provou antes o device e o BDF completos.
    for linha in uteis:
        if "Device Name:" in linha:
            nome = linha.split("Device Name:", 1)[1].strip()
            if nome in nomes_vulkan:
                return True
    devid = device_id.lower().removeprefix("0x")
    # Nome comercial/codename sozinho não identifica uma placa física.
    return bool(re.search(r"(?<![0-9a-f])(?:0x)?" + re.escape(devid) + r"(?![0-9a-f])", baixo)) and bdf.lower() in baixo


def e_root(euid):
    return euid == 0


def pendencias_carga(root, placa_ok, junction, ferramentas, memtest_ok, pasta_existe, sem_estresse):
    """Lista tudo o que impede a carga. A chamada imprime a lista inteira e sai antes de subir processo."""
    faltas = []
    if root:
        faltas.append("está rodando como root; use o usuário normal, sem sudo")
    if not placa_ok:
        faltas.append("não há uma única AMD selecionada com o link do driver amdgpu")
    if not sem_estresse:
        pode, motivo = pode_iniciar_carga(junction)
        if not pode:
            faltas.append(motivo)
        presentes = set(ferramentas or [])
        if not any(nome in presentes for nome in ("glmark2-drm", "vkmark")):
            faltas.append("falta glmark2-drm ou vkmark")
        if not memtest_ok:
            faltas.append("memtest_vulkan v0.5.0 não conferido (tar.xz com o SHA-256 do release)")
    if pasta_existe:
        faltas.append("a pasta de saída já existe; escolha uma pasta nova")
    return faltas


def pendencias_backend(tem_vkmark, ajuda_vkmark, tem_glmark_drm, dri_legivel, conectores, sem_console):
    """Servidor sem monitor: glmark2-drm e vkmark com KMS são compatíveis.
    A palavra headless na ajuda, o conector e o terminal não rejeitam essas ferramentas.
    """
    del ajuda_vkmark, dri_legivel, conectores, sem_console
    if tem_vkmark or tem_glmark_drm:
        return []
    return ["falta vkmark ou glmark2-drm"]


def arquivo_regular(path):
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISREG(st.st_mode)


def tipo_imagem(data):
    if data.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    return None


def ler_regular(path, limite=30 * 1024 * 1024):
    if not arquivo_regular(path):
        raise OSError("não é arquivo regular: " + str(path))
    flags = os.O_RDONLY
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(path, flags)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise OSError("o descritor não é arquivo regular")
        if st.st_size > limite:
            raise OSError("arquivo grande demais")
        return os.read(fd, st.st_size)
    finally:
        os.close(fd)


def strip_jpeg(data):
    if not data.startswith(b"\xff\xd8"):
        raise ValueError("jpeg inválido")
    out = bytearray(b"\xff\xd8")
    i = 2
    while i < len(data):
        if data[i] != 0xFF:
            break
        while i < len(data) and data[i] == 0xFF:
            i += 1
        if i >= len(data):
            break
        marker = data[i]
        i += 1
        if marker == 0xD9:
            out += b"\xff\xd9"
            break
        if marker == 0xDA:
            if i + 2 > len(data):
                break
            seglen = int.from_bytes(data[i:i + 2], "big")
            out += b"\xff\xda" + data[i:i + 2 + seglen]
            i += 2 + seglen
            while i < len(data):
                if data[i] == 0xFF and i + 1 < len(data) and data[i + 1] == 0xD9:
                    out += b"\xff\xd9"
                    return bytes(out)
                out.append(data[i])
                i += 1
            break
        if marker == 0x01 or 0xD0 <= marker <= 0xD7:
            out += bytes((0xFF, marker))
            continue
        if i + 2 > len(data):
            break
        seglen = int.from_bytes(data[i:i + 2], "big")
        segmento = data[i:i + 2 + seglen]
        i += 2 + seglen
        if 0xE1 <= marker <= 0xEF or marker == 0xFE:
            continue
        out += bytes((0xFF, marker)) + segmento
    return bytes(out)


def strip_png(data):
    assinatura = b"\x89PNG\r\n\x1a\n"
    if not data.startswith(assinatura):
        raise ValueError("png inválido")
    manter = {b"IHDR", b"PLTE", b"IDAT", b"IEND", b"tRNS"}
    out = bytearray(assinatura)
    i = 8
    while i + 8 <= len(data):
        length = int.from_bytes(data[i:i + 4], "big")
        ctype = data[i + 4:i + 8]
        pedaco = data[i:i + 12 + length]
        i += 12 + length
        if ctype in manter:
            out += pedaco
        if ctype == b"IEND":
            break
    return bytes(out)


def imagem_publica(data):
    tipo = tipo_imagem(data)
    if tipo == "jpeg":
        return strip_jpeg(data)
    if tipo == "png":
        return strip_png(data)
    raise ValueError("só entram JPEG e PNG regulares na vitrine")


def caminho_sem_link(path):
    path = os.path.abspath(path)
    atual = os.path.splitdrive(path)[0] + os.sep
    resto = path[len(atual):]
    for parte in resto.split(os.sep):
        if not parte:
            continue
        atual = os.path.join(atual, parte)
        if os.path.islink(atual):
            raise OSError("link no caminho: " + atual)
    return path


def criar_pasta_privada(path):
    path = caminho_sem_link(path)
    if os.path.lexists(path):
        raise FileExistsError("a pasta já existe; use uma pasta nova: " + path)
    os.mkdir(path, 0o700)
    return path


def escrever_exclusivo(path, data, texto=False, mode=0o600):
    path = caminho_sem_link(path)
    if os.path.lexists(path):
        raise FileExistsError(path)
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(path, flags, mode)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") if texto else os.fdopen(fd, "wb") as handle:
        handle.write(data)


def sha256_arquivo(path):
    digest = hashlib.sha256()
    bruto = ler_regular(path)
    digest.update(bruto)
    return digest.hexdigest(), bruto


def conferir_memtest_tar(path):
    bruto, detalhe = _bytes_tar_memtest(path)
    if bruto is None:
        return False, detalhe
    return True, detalhe


def membro_tar_recusado(nome, symlink, hardlink):
    return bool(symlink or hardlink or nome.startswith("/") or ".." in nome.split("/"))


def _bytes_tar_memtest(path):
    if os.path.basename(path) != MEMTEST_TAR_NOME:
        return None, "o arquivo tem de se chamar " + MEMTEST_TAR_NOME
    if not arquivo_regular(path):
        return None, "memtest_vulkan precisa ser um arquivo regular, não um link"
    digest, bruto = sha256_arquivo(path)
    if digest != MEMTEST_TAR_SHA256:
        return None, "SHA-256 não é o do release v0.5.0 publicado no GitHub"
    return bruto, digest


def extrair_memtest(tar_path, destino):
    bruto, detalhe = _bytes_tar_memtest(tar_path)
    if bruto is None:
        raise OSError(detalhe)
    destino = criar_pasta_privada(destino)
    with tarfile.open(fileobj=io.BytesIO(bruto), mode="r:xz") as tar:
        membros = tar.getmembers()
        for membro in membros:
            if membro_tar_recusado(membro.name, membro.issym(), membro.islnk()):
                raise OSError("o tar tem um caminho recusado: " + membro.name)
            if not (membro.isdir() or membro.isreg()):
                raise OSError("o tar tem um tipo não previsto: " + membro.name)
        tar.extractall(destino, filter="data")
    binario = None
    for raiz, _dirs, arquivos in os.walk(destino):
        if "memtest_vulkan" in arquivos:
            candidato = os.path.join(raiz, "memtest_vulkan")
            if arquivo_regular(candidato):
                binario = candidato
                break
    if not binario:
        raise OSError("o tar v0.5.0 não trouxe o executável memtest_vulkan")
    return binario


def ambiente_gpu(bdf, device_id=None):
    env = os.environ.copy()
    compacto = (bdf or "").replace(":", "_").replace(".", "_")
    if compacto:
        env["DRI_PRIME"] = "pci-" + compacto
    if device_id:
        env["MESA_VK_DEVICE_SELECT"] = "1002:" + device_id.lower().removeprefix("0x")
    else:
        env.pop("MESA_VK_DEVICE_SELECT", None)
    env.pop("AMD_VULKAN_ICD", None)
    return env
