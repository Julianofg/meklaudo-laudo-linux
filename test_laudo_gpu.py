"""Testes dos critérios que a revisão recusou. Não ligam a GPU."""

from __future__ import annotations

import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import gerar_laudo_gpu as gerador
import laudo_seguranca as seg

LINHA_68 = (
    "[drm:amdgpu_job_timedout [amdgpu]] *ERROR* ring gfx_0.0.0 timeout, "
    "signaled seq=100, emitted seq=110"
)


class SegurancaTest(unittest.TestCase):
    def test_journal_grande_legivel_nao_vira_falta_de_permissao(self):
        from unittest.mock import patch
        def journal_lento(cmd, **kwargs):
            self.assertEqual(cmd[0], "journalctl")
            if kwargs["timeout"] < 60:
                raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])
            return "2026-11-30T21:44:31-03:00 host kernel: Linux boot\n"
        with patch.object(subprocess, "check_output", side_effect=journal_lento):
            leitura = gerador.ler_kernel()
        self.assertTrue(leitura["ok"])
        self.assertFalse(leitura["truncado"])
        self.assertEqual(leitura["fonte"], "journalctl -k -b")

    def test_resumo_kernel_agrupa_ordena_e_nao_duplica_janelas(self):
        inicio = "2026-11-30T21:44:00-03:00 host kernel: Linux boot"
        ring1 = "2026-12-01T01:00:00-03:00 host kernel: amdgpu 0000:05:00.0: ring gfx timeout"
        ring2 = "2026-12-01T02:00:00-03:00 host kernel: amdgpu 0000:05:00.0: ring gfx timeout"
        reset = "2026-12-01T03:00:00-03:00 host kernel: amdgpu 0000:05:00.0: GPU reset begin!"
        outro = "2026-12-01T04:00:00-03:00 host kernel: amdgpu 0000:05:00.0: *ERROR* falha extra"
        alheia = ring1.replace("05:00.0", "06:00.0")
        def leitura(texto):
            return {"ok": True, "texto": texto, "fonte": "journalctl -k -b", "truncado": False}
        log = seg.juntar_kernel([leitura("\n".join([inicio, ring2, reset, ring1, outro, alheia])), leitura(ring2)], "0000:05:00.0")
        self.assertEqual(log["total"], 4)
        self.assertEqual(log["inicio_registro"], "2026-11-30T21:44:00-03:00")
        por_tipo = {item["tipo"]: item for item in log["por_tipo"]}
        self.assertEqual(por_tipo["ring timeout"], {"tipo": "ring timeout", "quantidade": 2, "primeira": "2026-12-01T01:00:00-03:00", "ultima": "2026-12-01T02:00:00-03:00"})
        self.assertEqual(por_tipo["GPU reset"]["quantidade"], 1)
        self.assertEqual(por_tipo["Outros erros amdgpu"]["quantidade"], 1)
        self.assertEqual(log["ring_timeout"], 2)
        self.assertEqual(log["gpu_reset"], 1)
        self.assertEqual(gerador.classificar_log(log["readable"], log["ring_timeout"], log["gpu_reset"], log["incompleto"]), "reprovado")
        zero = seg.juntar_kernel([leitura(inicio + "\namdgpu: inicializado")], "0000:05:00.0")
        self.assertEqual(zero["total"], 0)
        self.assertEqual(zero["por_tipo"], [])
        vazio = seg.juntar_kernel([leitura("-- No entries --")], "0000:05:00.0")
        self.assertIsNone(vazio["total"])
        self.assertIsNone(vazio["inicio_registro"])

    def test_resumo_kernel_incompleto_sem_data_nao_inventa_zero_ou_inicio(self):
        for texto in ("", "[Mon Nov 30 21:44:00 2026] amdgpu inicializado"):
            log = seg.juntar_kernel([{"ok": bool(texto), "texto": texto, "truncado": True}], "0000:05:00.0")
            self.assertIsNone(log["total"])
            self.assertIsNone(log["inicio_registro"])
            self.assertNotIn("0 erros", gerador.kernel_html(log))
        log = seg.juntar_kernel([{"ok": True, "texto": LINHA_68, "truncado": True}], "0000:05:00.0")
        self.assertEqual(log["total"], 1)
        self.assertIsNone(log["por_tipo"][0]["primeira"])
        self.assertIn("registro incompleto", gerador.kernel_html(log))

    def test_janela_journal_vazia_preserva_boot_completo(self):
        from unittest.mock import patch
        with patch.object(gerador, "run_text", return_value=("-- No entries --", True)):
            janela = gerador.ler_kernel("2026-12-01 01:00:00")
        boot = {"ok": True, "texto": "2026-11-30T21:44:00-03:00 host kernel: Linux boot", "truncado": False}
        log = seg.juntar_kernel([boot, janela], "0000:05:00.0")
        self.assertEqual(log["total"], 0)
        self.assertFalse(log["incompleto"])
        self.assertEqual(gerador.classificar_log(log["readable"], log["ring_timeout"], log["gpu_reset"], log["incompleto"]), "aprovado")

    def test_snapshot_le_ocupacao_numerica_do_sysfs(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as pasta:
            dev = Path(pasta)
            (dev / "gpu_busy_percent").write_text("99\n")
            hwmon = dev / "hwmon" / "hwmon0"
            hwmon.mkdir(parents=True)
            (hwmon / "name").write_text("amdgpu\n")
            (hwmon / "power1_average").write_text("92000000\n")
            (hwmon / "power1_cap").write_text("100000000\n")
            amostra, _, _, _ = gerador.snapshot(str(dev))
            self.assertEqual(amostra["gpu_busy_percent"], 99)
            self.assertEqual(amostra["power_cap_w"], 100)
            (dev / "gpu_busy_percent").unlink()
            amostra, _, _, _ = gerador.snapshot(str(dev))
            self.assertIsNone(amostra["gpu_busy_percent"])

    def test_sensor_ausente_nao_inicia(self):
        pode, motivo = seg.pode_iniciar_carga(None)
        self.assertFalse(pode)
        self.assertIn("não inicia", motivo)
        faltas = seg.pendencias_carga(False, True, None, ["vkmark"], True, False, False)
        self.assertTrue(any("junction" in item for item in faltas))

        original = gerador.snapshot

        def sem_sensor(_dev):
            return {"temp_junction_c": None}, {}, {}, {}

        gerador.snapshot = sem_sensor
        try:
            saida = gerador.stress_run("device", "0000:05:00.0", 30, HERE, "ausente.tar.xz")
        finally:
            gerador.snapshot = original
        self.assertFalse(saida["executado"])
        self.assertIn("não inicia", saida["motivo"])

    def test_sensor_some_no_meio_mata_processo(self):
        proc = seg.spawn_sleep_teste()
        grupo = seg.GrupoProc(proc)
        visitas = {"n": 0}

        def ler():
            visitas["n"] += 1
            if visitas["n"] >= 2:
                return None
            return {"temp_edge_c": 40, "temp_junction_c": 50}

        try:
            estado, _amostras, _sob = seg.vigiar(ler, [grupo], 30, intervalo=0.05)
        finally:
            if seg.grupo_vivo(grupo):
                seg.encerrar_grupos([grupo])
            seg._limpar_marca(proc)
        self.assertTrue(estado["abortar"])
        self.assertFalse(estado["corte"])
        self.assertFalse(seg.grupo_vivo(grupo))
        plano = seg.plano_encerramento(2)
        self.assertEqual(
            plano,
            [
                ("INT", 0),
                ("INT", 1),
                ("ESPERAR", None),
                ("KILL", 0),
                ("KILL", 1),
                ("CONFIRMAR", None),
            ],
        )
        self.assertLess(
            [fase for fase, _i in plano].index("KILL"),
            len(plano) - 1,
        )

    def test_cinco_leituras_quentes_cortam(self):
        estado = seg.novo_estado_termico()
        for i in range(4):
            seg.aplicar_leitura(estado, 105, 1000.0 + (i * 0.2))
            self.assertFalse(estado["corte"])
        seg.aplicar_leitura(estado, 105, 1000.8)
        self.assertTrue(estado["corte"])

        proc = seg.spawn_sleep_teste()
        grupo = seg.GrupoProc(proc)

        def ler():
            return {"temp_edge_c": 70, "temp_junction_c": 105}

        try:
            estado, amostras, _sob = seg.vigiar(ler, [grupo], 30, intervalo=0)
        finally:
            if seg.grupo_vivo(grupo):
                seg.encerrar_grupos([grupo])
        self.assertTrue(estado["corte"])
        self.assertGreaterEqual(len(amostras), 5)
        self.assertFalse(seg.grupo_vivo(grupo))

    def test_sessenta_de_novecentos_e_inconclusivo(self):
        self.assertFalse(seg.janela_valida(900, 60, 1))
        criterios = [
            {"status": "nao_disponivel"},
            {"status": "nao_disponivel"},
            {"status": "aprovado"},
            {"status": "aprovado"},
        ]
        self.assertEqual(gerador.classificar_geral(criterios, False), "inconclusivo")
        with open(gerador.__file__, encoding="utf-8") as handle:
            fonte = handle.read()
        self.assertNotIn("piso = 60", fonte)

    def test_llvmpipe_fica_inconclusivo(self):
        log = (
            "memtest_vulkan v0.5.0\n"
            "Testing 1: Bus=0x05:00 DevId=0x0000 llvmpipe (LLVM 15.0.0)\n"
            "Standard 5-minute test PASSed!\n"
        )
        resultado = seg.parse_vram_log(log, "0000:05:00.0", 0, True, device_id="0x73ff")
        self.assertIsNone(resultado["erros"])
        self.assertFalse(resultado["dispositivo_ok"])
        self.assertFalse(resultado["passou"])
        self.assertEqual(
            gerador.classificar_vram(None, True, False, 0, False),
            "nao_disponivel",
        )
        self.assertEqual(
            gerador.classificar_geral(
                [
                    {"status": "aprovado"},
                    {"status": "aprovado"},
                    {"status": "nao_disponivel"},
                    {"status": "aprovado"},
                ],
                False,
            ),
            "inconclusivo",
        )
        menu = (
            "Device 0: llvmpipe (LLVM)\n"
            "GL_RENDERER: AMD Radeon RX 6600 (radeonsi, navi23) 73ff 0000:05:00.0\n"
        )
        self.assertTrue(seg.render_confirma_placa(menu, "0000:05:00.0", "0x73ff"))
        self.assertFalse(
            seg.render_confirma_placa("GL_RENDERER: llvmpipe (LLVM 15.0.7)\n", "0000:05:00.0")
        )

    def test_ring_timeout_do_kernel_68(self):
        outra = "amdgpu 0000:03:00.0: ring gfx_0.0.0 timeout, signaled seq=1, emitted seq=2"
        nossa = "amdgpu 0000:05:00.0: ring gfx_0.0.0 timeout, signaled seq=9, emitted seq=11"
        self.assertEqual(seg.analisar_kernel_texto(LINHA_68, "0000:05:00.0")["ring_timeout"], 1)
        self.assertEqual(seg.analisar_kernel_texto(outra, "0000:05:00.0")["ring_timeout"], 0)
        self.assertEqual(seg.analisar_kernel_texto(nossa, "0000:05:00.0")["ring_timeout"], 1)
        self.assertEqual(
            seg.analisar_kernel_texto("amdgpu: GPU reset begin!", "0000:05:00.0")["gpu_reset"],
            1,
        )
        boot = {
            "ok": True,
            "texto": LINHA_68 + "\n" + outra,
            "fonte": "journalctl -k -b",
            "truncado": False,
        }
        falha = {"ok": False, "texto": "", "fonte": None, "truncado": True}
        junto = seg.juntar_kernel([boot, falha], "0000:05:00.0")
        self.assertEqual(junto["ring_timeout"], 1)
        self.assertTrue(junto["readable"])
        incompleto = seg.juntar_kernel(
            [{"ok": True, "texto": "sem incidente", "fonte": "dmesg -T", "truncado": True}],
            "0000:05:00.0",
        )
        self.assertIsNone(incompleto["ring_timeout"])
        self.assertFalse(incompleto["readable"])
        self.assertEqual(gerador.classificar_log(True, 1, 0, True), "reprovado")
        self.assertEqual(gerador.classificar_log(False, None, None, True), "nao_disponivel")

    def test_vitrine_com_serial_mascarado_sem_foto_da_etiqueta(self):
        segredo = "ABCD1234"
        uid = "UID-SECRETO-9988"
        obs = "texto livre segredo"
        report = {
            "ident": {
                "model": "VGA compatible controller",
                "subsystem": "ASRock",
                "vendor_id": "0x1002",
                "device_id": "0x73ff",
                "revision": "c7",
                "subsystem_vendor": "0x1849",
                "subsystem_device": "0x5217",
                "vbios_version": "113-VBIOS-EXEMPLO",
                "serial": segredo,
                "gpu_unique_id": uid,
                "pci_bdf": "0000:05:00.0",
                "vram_total_mib": 8176,
                "vram_vendor": "Micron",
                "link_speed_current": "16.0 GT/s",
                "link_width_current": "16",
                "link_speed_max": None,
                "link_width_max": None,
            },
            "leitura": {},
            "clocks": {},
            "stress": gerador.empty_stress(),
            "veredito": {"geral": "inconclusivo", "criterios": [], "corte_seguranca": False},
            "meta": {"previa": False, "generated_at": "t", "hostname": "h", "os_kernel": "k"},
            "proveniencia": {
                "observacao": obs,
                "preco_pago_brl": 1000,
                "data_compra": "01/2020",
                "loja": "LOJA-SECRETA",
                "nota_fiscal_presente": True,
                "caixa_presente": True,
                "mineracao": False,
                "horas_uso_aprox": 10,
                "acessorios": "cabo",
            },
            "fotos": [
                {"papel": "serial", "nome": "serial.jpg", "sha256": "abc", "arquivo": "fotos/serial.jpg"},
                {"papel": "frente", "nome": "frente.jpg", "sha256": "def", "arquivo": "fotos/frente.jpg"},
            ],
            "contexto": {"horas_gpu_projetadas": 120.2, "aviso_horas": "não é um contador da placa"},
        }
        html = gerador.render_html(report, vitrine=True)
        for proibido in (
            segredo,
            uid,
            obs,
            "serial.jpg",
            "1000",
            "01/2020",
            "LOJA-SECRETA",
            "120.2",
            "cabo",
        ):
            self.assertNotIn(proibido, html)
        self.assertIn("frente.jpg", html)
        self.assertIn("•••• 1234", html)
        self.assertIn("Nota fiscal presente", html)
        completo = gerador.render_html(report, vitrine=False)
        self.assertIn(segredo, completo)
        app1 = b"ABCD1234-EXIF"
        jpeg = b"\xff\xd8" + b"\xff\xe1" + (len(app1) + 2).to_bytes(2, "big") + app1
        jpeg += b"\xff\xda\x00\x02\x00\x00\xff\xd9"
        publico = seg.imagem_publica(jpeg)
        self.assertNotIn(app1, publico)
        self.assertTrue(seg.membro_tar_recusado("link", True, False))
        self.assertTrue(seg.membro_tar_recusado("/tmp/memtest_vulkan", False, False))
        self.assertTrue(seg.membro_tar_recusado("dir/../memtest_vulkan", False, False))
        self.assertFalse(seg.membro_tar_recusado("memtest_vulkan", False, False))
        self.assertTrue(seg.e_root(0))
        self.assertFalse(seg.e_root(1000))
        self.assertNotIn("\r", gerador.csv_texto([{"t_s": 0, "temp_edge_c": 1}]))

    def test_autoverificacao_falha_nao_inicia_carga(self):
        seg.provar_encerramento()
        self.assertEqual(
            seg.plano_encerramento(1, "TERM"),
            [("TERM", 0), ("ESPERAR", None), ("KILL", 0), ("CONFIRMAR", None)],
        )
        self.assertFalse(seg.vida_apos_reap(True, False))
        self.assertTrue(seg.vida_apos_reap(False, False))
        self.assertFalse(seg.pode_iniciar_carga(float("nan"))[0])

        def falha():
            raise RuntimeError("não consegui encerrar o processo de teste")

        original_prova = gerador.seg.provar_encerramento
        original_snap = gerador.snapshot
        original_extrair = gerador.seg.extrair_memtest
        gerador.seg.provar_encerramento = falha
        gerador.snapshot = lambda _dev: (
            {"temp_junction_c": 40, "temp_edge_c": 40},
            {},
            {},
            {},
        )

        def nao_extrai(_tar, _dest):
            raise AssertionError("a carga não podia extrair o memtest")

        gerador.seg.extrair_memtest = nao_extrai
        try:
            saida = gerador.stress_run("device", "0000:05:00.0", 30, HERE, "ausente.tar.xz")
        finally:
            gerador.seg.provar_encerramento = original_prova
            gerador.snapshot = original_snap
            gerador.seg.extrair_memtest = original_extrair
        self.assertFalse(saida["executado"])
        self.assertTrue(saida["bloqueado"])
        self.assertIn("não começa", saida["motivo"])

    def test_3d_parando_cedo_fica_inconclusivo(self):
        self.assertEqual(seg.classificar_janela_3d(900, 3, False, 0), "inconclusivo")
        self.assertEqual(
            seg.classificar_janela_3d(900, 3, False, -11, reset_gpu=True),
            "reprovado",
        )
        self.assertEqual(seg.classificar_janela_3d(900, 850, False, 0), "reprovado")
        self.assertEqual(
            seg.classificar_janela_3d(900, 850, [60.0 * i for i in range(1, 16)], -2, sinais_supervisor=[2]),
            "sustentou",
        )
        self.assertEqual(
            gerador.classificar_geral(
                [{"status": "nao_disponivel"}] * 4,
                False,
            ),
            "inconclusivo",
        )
        self.assertFalse(
            seg.render_confirma_placa(
                "GL_RENDERER: AMD Radeon RX 7900 XT (radv, navi31)\n",
                "0000:05:00.0",
            )
        )
        self.assertEqual(
            seg.analisar_kernel_texto("nouveau: GPU reset begin!", "0000:05:00.0")["gpu_reset"],
            0,
        )
        vazio = seg.juntar_kernel(
            [{
                "ok": True,
                "texto": "-- No entries --",
                "fonte": "journalctl -k -b",
                "truncado": False,
            }],
            "0000:05:00.0",
        )
        self.assertFalse(vazio["readable"])
        self.assertIsNone(vazio["ring_timeout"])
        log = (
            "memtest_vulkan v0.5.0\n"
            "Testing 1: Bus=0x05:00 DevId=0x73FF AMD\n"
            "Standard 5-minute test PASSed!\n"
        )
        curto = seg.parse_vram_log(log, "0000:05:00.0", 0, True, cobriu_janela=False, device_id="0x73ff")
        self.assertFalse(curto["passou"])
        self.assertIsNone(curto["erros"])
        self.assertEqual(seg.pendencias_backend(True, "--winsys headless", False, False, [], True), [])

    def test_um_avanco_nao_valida_a_carga(self):
        um = [2.0]
        self.assertLess(seg.fracao_avanco(um, 900), 0.90)
        self.assertEqual(seg.classificar_janela_3d(900, 899, um, -9), "inconclusivo")
        parado = [60.0, 120.0, 180.0]
        self.assertEqual(seg.classificar_janela_3d(900, 899, parado, 0), "inconclusivo")
        continuo = [60.0 * i for i in range(1, 16)]
        self.assertGreaterEqual(seg.fracao_avanco(continuo, 900), 0.90)
        self.assertEqual(seg.classificar_janela_3d(900, 899, continuo, -2, sinais_supervisor=[2]), "sustentou")
        self.assertEqual(seg.classificar_janela_3d(900, 899, [], 0), "reprovado")
        marcas = []
        anterior = seg.registrar_avanco(None, 10, 0.0, marcas)
        anterior = seg.registrar_avanco(anterior, 11, 2.0, marcas)
        seg.registrar_avanco(anterior, 11, 40.0, marcas)
        self.assertEqual(marcas, [2.0])
        self.assertEqual(seg.fracao_avanco(True, 900), 0.0)

    def test_servidor_sem_monitor_aceita_drm_e_kms(self):
        self.assertEqual(
            seg.pendencias_backend(False, "", True, False, [], True),
            [],
        )
        self.assertEqual(
            seg.pendencias_backend(
                True, "xcb wayland kms", False, False, ["disconnected"], True
            ),
            [],
        )
        self.assertTrue(
            seg.pendencias_backend(False, "headless", False, True, ["connected"], False)
        )
        original = gerador.which

        def falso(nome):
            return "/usr/bin/" + nome if nome in ("glmark2-drm", "vkmark") else None

        gerador.which = falso
        original_plugin = gerador.plugin_vkmark
        gerador.plugin_vkmark = lambda nome: nome == "kms"
        try:
            lista = gerador.candidatos_3d(90, ajuda_vkmark="", drm_ok=False, grafico="")
        finally:
            gerador.which = original
            gerador.plugin_vkmark = original_plugin
        rotulos = [rotulo for _cmd, rotulo in lista]
        self.assertIn("glmark2-drm", rotulos)
        self.assertIn("vkmark --winsys kms", rotulos)
        self.assertNotIn("vkmark --winsys xcb", rotulos)
        for cmd, _rotulo in lista:
            self.assertNotIn("--off-screen", cmd)
            self.assertTrue(any(":duration=" in parte for parte in cmd))

    def test_desktop_x11_prefere_xcb_e_nao_pede_drm_master(self):
        original = gerador.which
        original_plugin = gerador.plugin_vkmark

        def falso(nome):
            return "/usr/bin/" + nome if nome in ("glmark2-drm", "vkmark", "glmark2-x11") else None

        gerador.which = falso
        gerador.plugin_vkmark = lambda nome: nome == "xcb"
        try:
            lista = gerador.candidatos_3d(90, grafico="x11")
        finally:
            gerador.which = original
            gerador.plugin_vkmark = original_plugin
        rotulos = [rotulo for _cmd, rotulo in lista]
        self.assertEqual(rotulos[0], "vkmark --winsys xcb")
        self.assertNotIn("glmark2-drm", rotulos)
        self.assertNotIn("vkmark --winsys kms", rotulos)
        self.assertNotIn("vkmark --winsys headless", rotulos)
        cmd = lista[0][0]
        self.assertIn("--winsys", cmd)
        self.assertIn("xcb", cmd)
        self.assertTrue(any("vertex:duration=" in parte for parte in cmd))
        self.assertIn("--run-forever", cmd)

    def test_sonda_rejeita_llvmpipe_e_aceita_radv_navi23(self):
        drm = (
            "GL_RENDERER:    llvmpipe (LLVM 20.1.2, 256 bits)\n"
            "Error: Failed to become DRM master (hint: glmark2-drm needs to be run in a VT)\n"
        )
        self.assertEqual(gerador.avaliar_sonda_3d(drm, True, "0000:05:00.0"), "rejeita")
        xcb = (
            "Vendor ID:      0x1002\n"
            "Device ID:      0x73FF\n"
            "Device Name:    AMD Radeon RX 6600 (RADV NAVI23) 73ff 0000:05:00.0\n"
        )
        self.assertEqual(gerador.avaliar_sonda_3d(xcb, True, "0000:05:00.0", "0x73ff"), "confirma")
        self.assertFalse(gerador.deve_iniciar_memtest(False))
        self.assertTrue(gerador.deve_iniciar_memtest(True))

    def test_cenas_vkmark_avancam_antes_do_fim_da_janela_curta(self):
        # A prova de 15 s terminava antes do primeiro FPS da cena de 30 s.
        # Simula até 2 s de atraso na coleta do resultado de cada cena.
        for duracao in (15, 120, 900):
            with self.subTest(duracao=duracao):
                args = gerador._cenas_vkmark(duracao)
                cenas = args[1::2]
                fatias = [int(cena.rsplit("=", 1)[1]) for cena in cenas]
                self.assertTrue(all(0 < fatia <= 15 for fatia in fatias))
                # A lista tem de passar da janela: 60×15 s = 900 s acaba junto com o prazo.
                self.assertGreaterEqual(sum(fatias), duracao + 60)
                self.assertGreater(
                    sum(1 for cena in cenas if cena.startswith("vertex:")),
                    1,
                )
                marcas = []
                fim = 0
                for fatia in fatias:
                    fim += fatia
                    if fim + 2 < duracao:
                        marcas.append(fim + 2)
                self.assertEqual(seg.fracao_avanco(marcas, duracao), 1.0)
                self.assertEqual(
                    seg.classificar_janela_3d(duracao, duracao - 1, marcas, -2, sinais_supervisor=[2]),
                    "sustentou" if duracao >= 900 else "inconclusivo",
                )

    def test_vigiar_relanca_o_3d_e_mantem_o_memtest_ate_o_prazo(self):
        import signal
        import time

        proc = seg.spawn_sleep_teste()
        grupo = seg.GrupoProc(proc)
        proc_vram = seg.spawn_sleep_teste()
        grupo_vram = seg.GrupoProc(proc_vram)
        self.assertIsNotNone(grupo.pgid)
        t0 = time.monotonic()
        controle = {"matou": False, "relancou": 0}
        extras = []

        def ler():
            if not controle["matou"] and time.monotonic() - t0 > 3.2:
                os.killpg(grupo.pgid, signal.SIGKILL)
                controle["matou"] = True
            return {"temp_edge_c": 40, "temp_junction_c": 50}

        def religar():
            controle["relancou"] += 1
            novo_proc = seg.spawn_sleep_teste()
            novo = seg.GrupoProc(novo_proc)
            extras.append((novo, novo_proc))
            return novo

        try:
            estado, amostras, sob = seg.vigiar(
                ler,
                [grupo, grupo_vram],
                6.2,
                intervalo=0.05,
                grupo_3d=grupo,
                grupo_vram=grupo_vram,
                religar_3d=religar,
                vida_min_religar=0.2,
            )
        finally:
            seg.encerrar_grupos([grupo, grupo_vram] + [item[0] for item in extras])
            seg._limpar_marca(proc)
            seg._limpar_marca(proc_vram)
            for _novo, novo_proc in extras:
                seg._limpar_marca(novo_proc)
        self.assertTrue(controle["matou"])
        self.assertEqual(controle["relancou"], 0)
        self.assertFalse(estado["abortar"])
        self.assertFalse(estado["corte"])
        self.assertGreater(len(amostras), 40)
        self.assertLess(sob, 5.4)
        self.assertTrue(estado["falha_3d"])
        self.assertEqual(estado["rodadas_3d"][0]["codigo"], -9)
        self.assertLess(estado["sob_vram"], 5.4)

    def test_carga_leve_ou_sem_medicao_nao_valida_termica(self):
        forte = {"gpu_busy_percent": 99, "power_avg_w": 92, "power_cap_w": 100, "power_cap_default_w": 100}
        for amostras, esperado in (
            ([], False),
            ([{}] * 10, False),
            ([dict(forte, power_avg_w=20)] * 10, False),
            ([dict(forte, gpu_busy_percent=20)] * 10, False),
            ([forte] * 8 + [{}] * 2, False),
            ([forte] * 9 + [{}], False),
        ):
            with self.subTest(amostras=amostras):
                self.assertEqual(gerador.carga_termica_suficiente(amostras), esperado)
        stress = gerador.empty_stress()
        stress.update(
            janela_ok=True, motivo=None, amostras=[dict(forte, power_avg_w=20)],
            agregados={"delta_max_c": 5, "junction_max_c": 45},
        )
        report = gerador.build_report(
            {"placa_confirmada": True}, {}, {}, stress, {}, {}, [], None, False, {},
        )
        self.assertEqual(report["veredito"]["geral"], "inconclusivo")
        for criterio in report["veredito"]["criterios"][:2]:
            self.assertEqual(criterio["status"], "nao_disponivel")

    def test_csv_anterior_sem_ocupacao_e_teto_continua_legivel(self):
        campos = [c for c in gerador.CSV_FIELDS if c not in ("gpu_busy_percent", "power_cap_w")]
        texto = ",".join(campos) + "\n" + ",".join("0" for _ in campos) + "\n"
        amostras = gerador.amostras_do_csv(texto.encode("utf-8"))
        self.assertEqual(len(amostras), 1)
        self.assertIsNone(amostras[0]["gpu_busy_percent"])
        self.assertIsNone(amostras[0]["power_cap_w"])

    def test_codigo_72_e_interrupcao_limpa_e_nao_aprova_janela_curta(self):
        log = (
            "https://github.com/GpuZelenograd/memtest_vulkan v0.5.0 by GpuZelenograd\n"
            "Standard 5-minute test of 1: Bus=0x05:00 DevId=0x73FF   8GB "
            "AMD Radeon RX 6600 (RADV NAVI23)\n"
            "memtest_vulkan: no any errors, testing PASSed.\n"
        )
        curto = seg.parse_vram_log(log, "0000:05:00.0", 72, True, cobriu_janela=False, device_id="0x73ff")
        self.assertFalse(curto["passou"])
        self.assertIsNone(curto["erros"])
        self.assertIn("não cobre", curto["nota"])
        cheio = seg.parse_vram_log(log, "0000:05:00.0", 72, True, cobriu_janela=True, device_id="0x73ff")
        self.assertTrue(cheio["passou"])
        self.assertEqual(cheio["erros"], 0)
        abortou = seg.parse_vram_log(log, "0000:05:00.0", 68, True, cobriu_janela=True, device_id="0x73ff")
        self.assertFalse(abortou["passou"])
        self.assertIsNone(abortou["erros"])
        self.assertIn("ambígua", abortou["nota"])
        erro = seg.parse_vram_log(
            log + "total errors 1\n", "0000:05:00.0", 72, True, cobriu_janela=True,
            device_id="0x73ff")
        sem_pass = seg.parse_vram_log(
            log.replace("memtest_vulkan: no any errors, testing PASSed.\n", ""),
            "0000:05:00.0", 72, True, cobriu_janela=True, device_id="0x73ff",
        )
        outro_bdf = seg.parse_vram_log(log, "0000:06:00.0", 72, True, cobriu_janela=True, device_id="0x73ff")
        codigo_erro = seg.parse_vram_log(log, "0000:05:00.0", 66, True, cobriu_janela=True, device_id="0x73ff")
        for resultado, esperado in (
            (cheio, "aprovado"), (curto, "nao_disponivel"),
            (erro, "reprovado"), (abortou, "nao_disponivel"),
            (sem_pass, "nao_disponivel"), (outro_bdf, "nao_disponivel"),
            (codigo_erro, "nao_disponivel"),
        ):
            with self.subTest(resultado=resultado):
                self.assertEqual(
                    gerador.classificar_vram(
                        resultado["erros"], True, resultado["dispositivo_ok"],
                        resultado["codigo_saida"], resultado["passou"],
                    ),
                    esperado,
                )

    def test_autoteste_so_passa_se_tudo_passar_e_nao_liga_a_placa(self):
        import io
        from contextlib import redirect_stdout

        chamadas = []
        original_popen = __import__("subprocess").Popen

        def vigia(cmd, *args, **kwargs):
            chamadas.append(list(cmd))
            return original_popen(cmd, *args, **kwargs)

        originais = {
            "provar": gerador.seg.provar_encerramento,
            "find": gerador.find_amdgpu_card,
            "temps": gerador.read_temps_hwmon,
            "which": gerador.which,
            "tar": gerador.seg.conferir_memtest_tar,
            "kernel": gerador.ler_kernel,
            "popen": __import__("subprocess").Popen,
        }

        def instalar(passar_placa=True):
            gerador.seg.provar_encerramento = lambda: None
            gerador.find_amdgpu_card = lambda: {
                "confirmada": passar_placa,
                "dev_path": "device",
            }
            gerador.read_temps_hwmon = lambda _dev: {
                "fonte": "hwmon0",
                "temp_junction_c": 40,
            }
            gerador.which = lambda nome: "/usr/bin/" + nome if nome in ("glmark2-drm", "vkmark") else None
            gerador.seg.conferir_memtest_tar = lambda _path: (True, "digest")
            gerador.ler_kernel = lambda since=None: {"ok": True, "texto": "amdgpu", "fonte": "journalctl"}
            __import__("subprocess").Popen = vigia

        def restaurar():
            gerador.seg.provar_encerramento = originais["provar"]
            gerador.find_amdgpu_card = originais["find"]
            gerador.read_temps_hwmon = originais["temps"]
            gerador.which = originais["which"]
            gerador.seg.conferir_memtest_tar = originais["tar"]
            gerador.ler_kernel = originais["kernel"]
            __import__("subprocess").Popen = originais["popen"]

        try:
            instalar(True)
            buf = io.StringIO()
            with redirect_stdout(buf):
                codigo = gerador.autoteste_linux("memtest.tar.xz")
            texto = buf.getvalue()
            self.assertEqual(codigo, 0)
            self.assertEqual(texto.count("PASSOU"), 7)
            self.assertNotIn("FALHOU", texto)
            self.assertIn("backend sem DRM master", texto)
            self.assertIn("junction", texto)
            self.assertIn("AMD", texto)
            instalar(False)
            gerador.find_amdgpu_card = lambda: None
            buf = io.StringIO()
            with redirect_stdout(buf):
                codigo = gerador.autoteste_linux("memtest.tar.xz")
            self.assertEqual(codigo, 1)
            self.assertIn("FALHOU", buf.getvalue())
        finally:
            restaurar()
        for cmd in chamadas:
            junto = " ".join(str(parte) for parte in cmd)
            self.assertNotIn("vkmark", junto)
            self.assertNotIn("glmark2", junto)
            self.assertNotIn("memtest_vulkan", junto)

    def test_vitrine_com_links_validos(self):
        import json
        import re
        import shutil
        import tempfile
        from pathlib import Path

        tmp = Path(tempfile.mkdtemp())
        try:
            origem = tmp / "fotos"
            origem.mkdir()
            segredo = b"SEGREDOEXIF"
            jpeg = (
                b"\xff\xd8\xff\xe1"
                + (len(segredo) + 2).to_bytes(2, "big")
                + segredo
                + b"\xff\xda\x00\x02\x00\x00\xff\xd9"
            )
            def pedaco(tipo, dados):
                return len(dados).to_bytes(4, "big") + tipo + dados + b"\x00\x00\x00\x00"
            png = (
                b"\x89PNG\r\n\x1a\n"
                + pedaco(b"IHDR", b"\x00" * 13)
                + pedaco(b"tEXt", b"comment\x00" + segredo)
                + pedaco(b"IDAT", b"x")
                + pedaco(b"IEND", b"")
            )
            (origem / "frente.jpg").write_bytes(jpeg)
            (origem / "caixa.jpg").write_bytes(jpeg)
            (origem / "verso.png").write_bytes(png)
            (origem / "serial.jpg").write_bytes(jpeg)
            fotos = gerador.collect_photos(str(origem))
            saida = tmp / "laudo-novo"
            gerador.garantir_pasta_nova(str(saida))
            gerador.copy_photos(fotos, str(saida))
            ident = {
                "model": "VGA",
                "subsystem": "ASRock",
                "vendor_id": "0x1002",
                "device_id": "0x73ff",
                "revision": "c7",
                "subsystem_vendor": "0x1849",
                "subsystem_device": "0x5217",
                "vbios_version": "113-VBIOS-EXEMPLO",
                "serial": "ABCD1234",
                "gpu_unique_id": "UID-SECRETO-9988",
                "pci_bdf": "0000:05:00.0",
                "vram_total_mib": 8176,
                "vram_vendor": "Micron",
                "link_speed_current": "16.0 GT/s",
                "link_width_current": "16",
                "link_speed_max": None,
                "link_width_max": None,
                "driver": None,
                "placa_confirmada": False,
            }
            leitura = {"nota": None}
            stress = gerador.empty_stress()
            log_info = {
                "readable": False,
                "fonte": None,
                "ring_timeout": None,
                "gpu_reset": None,
                "linhas": [],
                "incompleto": True,
                "erro": "sem log",
            }
            prov = {
                "nota_fiscal_presente": True,
                "caixa_presente": True,
                "mineracao": False,
                "observacao": "texto livre segredo",
                "preco_pago_brl": 1000,
                "data_compra": "01/2020",
                "loja": "LOJA-SECRETA",
            }
            report = gerador.build_report(
                ident, leitura, {}, stress, log_info, prov, fotos, None, True, {}
            )
            report["meta"]["hostname"] = "HOST-SECRETO"
            report["meta"]["os_kernel"] = "KERNEL-SECRETO"
            paths = gerador.write_outputs(report, str(saida), [{"t_s": 0}])
            html_path = Path(paths["vitrine"])
            html = html_path.read_text(encoding="utf-8")
            self.assertNotIn("HOST-SECRETO", html)
            self.assertNotIn("KERNEL-SECRETO", html)
            self.assertNotIn("ABCD1234", html)
            self.assertNotIn("serial.jpg", html)
            fontes = re.findall(r'src="([^"]+)"', html)
            self.assertCountEqual(
                fontes,
                ["fotos/frente.jpg", "fotos/verso.png", "fotos/caixa.jpg"],
            )
            manifesto = json.loads((html_path.parent / "manifest.json").read_text(encoding="utf-8"))
            nomes = {item["nome"] for item in manifesto["arquivos"]}
            for fonte in fontes:
                self.assertNotIn("..", fonte)
                self.assertFalse(fonte.startswith("/"))
                alvo = (html_path.parent / fonte).resolve()
                self.assertTrue(alvo.is_file(), fonte)
                self.assertIn(fonte, nomes)
                self.assertNotIn(segredo, alvo.read_bytes())
            nota = tmp / "falso.pdf"
            nota.write_bytes(b"isto nao e pdf")
            declaracao = tmp / "prov.json"
            declaracao.write_text(
                json.dumps({
                    "nota_fiscal_arquivo": str(nota),
                    "nota_fiscal_presente": True,
                    "caixa_presente": False,
                    "mineracao": False,
                }),
                encoding="utf-8",
                newline="\n",
            )
            with self.assertRaises(SystemExit):
                gerador.load_provenance(str(declaracao))
            declaracao.write_text(
                json.dumps({"mineracao": "sim"}),
                encoding="utf-8",
                newline="\n",
            )
            with self.assertRaises(SystemExit):
                gerador.load_provenance(str(declaracao))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class ProvenienciaAusenteTest(unittest.TestCase):
    def test_sem_arquivo_o_laudo_diz_nao_informado(self):
        vazio = gerador.empty_provenance()
        self.assertTrue(all(valor is None for valor in vazio.values()))
        carregado, caminho = gerador.load_provenance(None)
        self.assertIsNone(caminho)
        self.assertEqual(carregado, vazio)
        report = {
            "ident": {
                "model": "VGA",
                "subsystem": "ASRock",
                "vendor_id": "0x1002",
                "device_id": "0x73ff",
                "revision": "c7",
                "subsystem_vendor": "0x1849",
                "subsystem_device": "0x5217",
                "vbios_version": "113",
                "serial": None,
                "gpu_unique_id": None,
                "pci_bdf": "0000:05:00.0",
                "vram_total_mib": 8176,
                "link_speed_current": None,
                "link_width_current": None,
                "link_speed_max": None,
                "link_width_max": None,
            },
            "leitura": {},
            "clocks": {},
            "stress": gerador.empty_stress(),
            "veredito": {"geral": "inconclusivo", "criterios": [], "corte_seguranca": False},
            "meta": {"previa": False, "generated_at": "t", "hostname": "h", "os_kernel": "k"},
            "proveniencia": vazio,
            "fotos": [],
        }
        html = gerador.render_html(report, vitrine=False)
        self.assertIn(
            "<tr><td>Data de compra</td><td>não informado</td><td>ausente</td></tr>",
            html,
        )
        self.assertIn(
            "<tr><td>Preço pago</td><td>não informado</td><td>ausente</td></tr>",
            html,
        )
        self.assertIn(
            "<tr><td>Uso em mineração</td><td>não informado</td><td>ausente</td></tr>",
            html,
        )
        self.assertNotIn("1000", html)
        self.assertNotIn("01/2020", html)
        vitrine = gerador.render_html(report, vitrine=True)
        self.assertIn(
            "<tr><td>Nota fiscal presente</td><td>não informado</td><td>ausente</td></tr>",
            vitrine,
        )
        self.assertNotIn("1000", vitrine)
        script = os.path.join(HERE, "laudo-gpu.sh")
        with open(script, encoding="utf-8") as handle:
            fonte = handle.read()
        self.assertNotIn("1000", fonte)
        self.assertNotIn("01/2020", fonte)
        self.assertNotIn("nota_fiscal_presente", fonte)
        self.assertIn("não informado", fonte)
        self.assertIn('--proveniencia "$ROOT/proveniencia.json"', fonte)
        sintaxe = subprocess.run(
            ["bash", "-n", script],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(sintaxe.returncode, 0, sintaxe.stderr)


class SudoSemSenhaTest(unittest.TestCase):
    """O script não pode culpar o repositório quando o sudo nem pediu senha."""

    def _rodar(self, falha, codigo, repo="0", pacotes="glmark2-drm vkmark"):
        env = os.environ.copy()
        env["LAUDO_TESTE_FALHA"] = falha
        env["LAUDO_TESTE_CODIGO"] = str(codigo)
        env["LAUDO_TESTE_REPO"] = str(repo)
        env["LAUDO_TESTE_PACOTES"] = pacotes
        env.pop("LAUDO_TESTE_SUDO", None)
        return subprocess.run(
            ["bash", os.path.join(HERE, "laudo-gpu.sh")],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_sudo_sem_senha_nao_culpa_repositorio(self):
        proc = self._rodar("instalar", 1, repo="1")
        texto = proc.stdout + proc.stderr
        self.assertEqual(proc.returncode, 1)
        self.assertIn("não pediu a senha", texto)
        self.assertIn("sudo apt-get install -y glmark2-drm vkmark", texto)
        self.assertNotIn("Arrume ou desligue o repositório", texto)

    def test_apt_que_rodou_e_falhou_ainda_aponta_o_repositorio(self):
        proc = self._rodar("instalar", 100, repo="1")
        texto = proc.stdout + proc.stderr
        self.assertEqual(proc.returncode, 1)
        self.assertIn("Arrume ou desligue o repositório", texto)
        self.assertNotIn("não pediu a senha", texto)

    def test_update_sem_senha_nao_fala_em_repositorio_de_terceiros(self):
        proc = self._rodar("update", 1)
        texto = proc.stdout + proc.stderr
        self.assertEqual(proc.returncode, 1)
        self.assertIn("não pediu a senha", texto)
        self.assertIn("sudo apt-get update", texto)
        self.assertNotIn("repositório de terceiros", texto)
        self.assertNotIn("REPO_COM_ERRO", texto)

    def test_update_do_apt_com_erro_segue_e_marca_o_repositorio(self):
        proc = self._rodar("update", 100)
        texto = proc.stdout + proc.stderr
        self.assertEqual(proc.returncode, 0)
        self.assertIn("repositório de terceiros", texto)
        self.assertIn("REPO_COM_ERRO", texto)
        self.assertNotIn("não pediu a senha", texto)


class AnexarFotosTest(unittest.TestCase):
    def test_anexa_fotos_sem_medir_de_novo_e_sem_mexer_no_original(self):
        import hashlib
        import json
        import shutil
        import tempfile
        from pathlib import Path

        def hashes(pasta):
            achados = {}
            for caminho in sorted(Path(pasta).rglob("*")):
                if caminho.is_symlink() or not caminho.is_file():
                    continue
                rel = caminho.relative_to(pasta).as_posix()
                achados[rel] = hashlib.sha256(caminho.read_bytes()).hexdigest()
            return achados

        tmp = Path(tempfile.mkdtemp())
        originais = {
            "find": gerador.find_amdgpu_card,
            "snap": gerador.snapshot,
            "live": gerador.collect_live,
            "stress": gerador.stress_run,
        }

        def estourou(*_args, **_kwargs):
            raise AssertionError("a placa não podia ser ligada")

        try:
            origem_fotos = tmp / "fotos"
            origem_fotos.mkdir()
            segredo = b"SEGREDOEXIFANEXO"
            jpeg = (
                b"\xff\xd8\xff\xe1"
                + (len(segredo) + 2).to_bytes(2, "big")
                + segredo
                + b"\xff\xda\x00\x02\x00\x00\xff\xd9"
            )

            def pedaco(tipo, dados):
                return len(dados).to_bytes(4, "big") + tipo + dados + b"\x00\x00\x00\x00"

            png = (
                b"\x89PNG\r\n\x1a\n"
                + pedaco(b"IHDR", b"\x00" * 13)
                + pedaco(b"tEXt", b"comment\x00" + segredo)
                + pedaco(b"IDAT", b"x")
                + pedaco(b"IEND", b"")
            )
            (origem_fotos / "frente.jpg").write_bytes(jpeg)
            (origem_fotos / "verso.png").write_bytes(png)
            (origem_fotos / "caixa.jpg").write_bytes(jpeg)
            (origem_fotos / "serial.jpg").write_bytes(jpeg)
            (origem_fotos / "nota.jpg").write_bytes(jpeg)

            ident = {
                "model": "VGA synthetic",
                "subsystem": "ASRock",
                "vendor_id": "0x1002",
                "device_id": "0x73ff",
                "revision": "c7",
                "subsystem_vendor": "0x1849",
                "subsystem_device": "0x5217",
                "vbios_version": "113-VBIOS-EXEMPLO",
                "serial": "SERIAL-PLANTA-9",
                "gpu_unique_id": "UID-PLANTA",
                "pci_bdf": "0000:05:00.0",
                "vram_total_mib": 8176,
                "vram_vendor": "Micron",
                "link_speed_current": "16.0 GT/s",
                "link_width_current": "16",
                "link_speed_max": None,
                "link_width_max": None,
                "driver": None,
                "placa_confirmada": True,
            }
            leitura = {
                "temp_edge_c": 45.0,
                "temp_junction_c": 46.0,
                "temp_mem_c": 44.0,
                "power_avg_w": 20.0,
                "nota": "leitura sintética",
            }
            linhas = [
                {
                    "t_iso": "2026-03-04T05:06:07-03:00",
                    "t_s": 0,
                    "temp_edge_c": 40,
                    "temp_junction_c": 41,
                    "temp_mem_c": None,
                    "power_avg_w": 30,
                    "fan_rpm": 1000,
                    "fan_pwm": 40,
                    "sclk_mhz": 500,
                    "mclk_mhz": 800,
                    "sclk_hwmon_mhz": None,
                    "mclk_hwmon_mhz": None,
                },
                {
                    "t_iso": "2026-03-04T05:06:08-03:00",
                    "t_s": 1,
                    "temp_edge_c": 42,
                    "temp_junction_c": 44,
                    "temp_mem_c": 40,
                    "power_avg_w": 80,
                    "fan_rpm": 1500,
                    "fan_pwm": 80,
                    "sclk_mhz": 2000,
                    "mclk_mhz": 875,
                    "sclk_hwmon_mhz": 2000,
                    "mclk_hwmon_mhz": 875,
                },
            ]
            stress = gerador.empty_stress()
            stress["amostras"] = linhas
            stress["agregados"] = gerador.agregados(linhas)
            log_info = {
                "readable": False,
                "fonte": None,
                "ring_timeout": None,
                "gpu_reset": None,
                "linhas": [],
                "incompleto": True,
                "erro": "sem log",
            }
            pacote = tmp / "pacote-vendedor"
            gerador.garantir_pasta_nova(str(pacote))
            report = gerador.build_report(
                ident,
                leitura,
                {"pp_dpm_sclk": [], "pp_dpm_mclk": [], "sclk_mhz": 500, "mclk_mhz": 800},
                stress,
                log_info,
                gerador.empty_provenance(),
                [],
                None,
                False,
                {},
            )
            report["veredito"] = {
                "geral": "aprovado",
                "corte_seguranca": False,
                "criterios": [{
                    "id": "planta",
                    "rotulo": "Critério plantado",
                    "status": "aprovado",
                    "detalhe": "VEREDITO-PLANTA-77",
                }],
            }
            report["stress"]["agregados"]["junction_max_c"] = 70.5
            report["meta"]["generated_at"] = "2026-03-04T05:06:07-03:00"
            report["meta"]["hostname"] = "host-medicao"
            gerador.write_outputs(report, str(pacote), linhas)
            antes = hashes(pacote)
            manifest_sha = hashlib.sha256((pacote / "manifest.json").read_bytes()).hexdigest()

            gerador.find_amdgpu_card = estourou
            gerador.snapshot = estourou
            gerador.collect_live = estourou
            gerador.stress_run = estourou

            destino = tmp / "pacote-dono"
            codigo = gerador.main([
                "--anexar-fotos", str(pacote),
                "--codigo", gerador.codigo_de_digest(manifest_sha),
                "--fotos", str(origem_fotos),
                "--saida", str(destino),
            ])
            self.assertEqual(codigo, 0)
            self.assertEqual(hashes(pacote), antes)

            antigo = json.loads((pacote / "laudo.json").read_text(encoding="utf-8"))
            novo = json.loads((destino / "laudo.json").read_text(encoding="utf-8"))
            for chave in ("ident", "leitura", "clocks", "stress", "veredito"):
                self.assertEqual(novo[chave], antigo[chave])
            self.assertEqual(novo["meta"]["generated_at"], "2026-03-04T05:06:07-03:00")
            self.assertEqual(novo["meta"]["hostname"], "host-medicao")
            self.assertEqual(novo["veredito"]["geral"], "aprovado")
            self.assertEqual(novo["stress"]["agregados"]["junction_max_c"], 70.5)
            self.assertEqual(novo["proveniencia"], antigo["proveniencia"])
            self.assertEqual(
                hashlib.sha256((destino / "telemetria.csv").read_bytes()).hexdigest(),
                antes["telemetria.csv"],
            )
            self.assertEqual(novo["meta"]["manifest_original_sha256"], manifest_sha)
            self.assertTrue(novo["meta"]["anexado_em"])

            html = (destino / "laudo.html").read_text(encoding="utf-8")
            vitrine = (destino / "publico" / "laudo-vitrine.html").read_text(encoding="utf-8")
            self.assertIn("VEREDITO-PLANTA-77", html)
            self.assertIn("VEREDITO-PLANTA-77", vitrine)
            self.assertIn("70.5", html)
            self.assertIn("SERIAL-PLANTA-9", html)
            self.assertIn("polyline", html)
            self.assertIn(manifest_sha, html)
            self.assertIn(manifest_sha, vitrine)
            self.assertNotIn("SERIAL-PLANTA-9", vitrine)
            self.assertNotIn("UID-PLANTA", vitrine)
            self.assertNotIn("nota.jpg", vitrine)
            self.assertNotIn("serial.jpg", vitrine)
            self.assertIn("fotos/frente.jpg", vitrine)
            self.assertIn("fotos/verso.png", vitrine)
            self.assertIn("fotos/caixa.jpg", vitrine)
            for nome in ("frente.jpg", "caixa.jpg", "verso.png"):
                publico = (destino / "publico" / "fotos" / nome).read_bytes()
                self.assertNotIn(segredo, publico)
            self.assertIn(segredo, (destino / "fotos" / "serial.jpg").read_bytes())
            self.assertIn(segredo, (destino / "fotos" / "nota.jpg").read_bytes())
            self.assertFalse((destino / "publico" / "fotos" / "serial.jpg").exists())
            self.assertFalse((destino / "publico" / "fotos" / "nota.jpg").exists())

            manifesto = json.loads((destino / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifesto["veredito"], "aprovado")
            self.assertEqual(manifesto["manifest_original_sha256"], manifest_sha)
            self.assertEqual(manifesto["anexado_em"], novo["meta"]["anexado_em"])
            self.assertEqual(manifesto["gerado_em"], "2026-03-04T05:06:07-03:00")
            for item in manifesto["arquivos"]:
                alvo = destino / item["nome"]
                self.assertEqual(hashlib.sha256(alvo.read_bytes()).hexdigest(), item["sha256"])
                self.assertEqual(alvo.stat().st_size, item["bytes"])
            vitrine_man = json.loads((destino / "publico" / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(vitrine_man["manifest_original_sha256"], manifest_sha)
            nomes_pub = {item["nome"] for item in vitrine_man["arquivos"]}
            self.assertIn("fotos/frente.jpg", nomes_pub)
            self.assertNotIn("fotos/serial.jpg", nomes_pub)
            self.assertNotIn("fotos/nota.jpg", nomes_pub)

            de_novo = gerador.main([
                "--anexar-fotos", str(pacote),
                "--codigo", gerador.codigo_de_digest(manifest_sha),
                "--fotos", str(origem_fotos),
                "--saida", str(destino),
            ])
            self.assertEqual(de_novo, 2)
            self.assertEqual(hashes(pacote), antes)

            adulterado = tmp / "pacote-adulterado"
            shutil.copytree(pacote, adulterado)
            cru = (adulterado / "telemetria.csv").read_bytes()
            self.assertIn(b"40", cru)
            (adulterado / "telemetria.csv").write_bytes(cru.replace(b"40", b"99", 1))
            recusado = tmp / "nao-deve-nascer"
            with self.assertRaises(SystemExit) as ctx:
                gerador.main([
                    "--anexar-fotos", str(adulterado),
                    "--codigo", gerador.codigo_de_digest(manifest_sha),
                    "--fotos", str(origem_fotos),
                    "--saida", str(recusado),
                ])
            self.assertIn("não confere", str(ctx.exception))
            self.assertFalse(recusado.exists())
            self.assertEqual(hashes(pacote), antes)

            with self.assertRaises(SystemExit) as ctx_dentro:
                gerador.main([
                    "--anexar-fotos", str(pacote),
                "--codigo", gerador.codigo_de_digest(manifest_sha),
                    "--fotos", str(origem_fotos),
                    "--saida", str(pacote / "com-fotos"),
                ])
            self.assertIn("dentro do pacote original", str(ctx_dentro.exception))
            self.assertFalse((pacote / "com-fotos").exists())
            self.assertEqual(hashes(pacote), antes)
        finally:
            gerador.find_amdgpu_card = originais["find"]
            gerador.snapshot = originais["snap"]
            gerador.collect_live = originais["live"]
            gerador.stress_run = originais["stress"]
            shutil.rmtree(tmp, ignore_errors=True)


class PlacasGenericasTest(unittest.TestCase):
    def montar(self, raiz, indice, device, nome, vendor="0x1002", driver="amdgpu", limites=True):
        from pathlib import Path
        from unittest.mock import patch
        bdf = f"0000:{indice + 5:02x}:00.0"
        dev = Path(raiz) / "devices" / bdf
        dev.mkdir(parents=True)
        (dev / "vendor").write_text(vendor)
        (dev / "device").write_text(device)
        (dev / "driver").symlink_to(Path(raiz) / "drivers" / driver)
        drm = Path(raiz) / "drm"
        card = drm / f"card{indice}"
        card.mkdir(parents=True)
        (card / "device").symlink_to(dev)
        hw = dev / "hwmon" / "hwmon0"
        hw.mkdir(parents=True)
        (hw / "name").write_text("amdgpu")
        (hw / "power1_cap").write_text("100000000")
        if limites:
            (hw / "temp2_crit").write_text("110000")
            (hw / "temp2_emergency").write_text("115000")
        lspci = f"{bdf} VGA compatible controller: Advanced Micro Devices, Inc. [AMD/ATI] {nome}\n"
        with patch.object(gerador, "run_text", return_value=(lspci, True)) as comando:
            ident = gerador.read_identity(str(card), str(dev))
            self.assertEqual(comando.call_args.args[0][-1], bdf)
        self.assertEqual(ident["model"], "Advanced Micro Devices, Inc. [AMD/ATI] " + nome)
        return dev, drm, bdf

    def test_rx6600_polaris_rx7600_identidade_sensores_e_limites(self):
        import tempfile
        from unittest.mock import patch
        for device, nome in [("0x73ff", "Navi 23 [Radeon RX 6600/6600 XT]"),
                             ("0x67df", "Ellesmere [Radeon RX 470/480/570/580/590]"),
                             ("0x7480", "Navi 33 [Radeon RX 7600]")]:
            with self.subTest(device=device), tempfile.TemporaryDirectory() as pasta, patch.dict(os.environ, {}, clear=True):
                dev, drm, bdf = self.montar(pasta, 0, device, nome)
                placa = gerador.find_amdgpu_card(drm_root=str(drm))
                self.assertTrue(placa["confirmada"])
                self.assertEqual(placa["device_id"], device)
                env = seg.ambiente_gpu(bdf, device)
                self.assertEqual(env["DRI_PRIME"], "pci-0000_05_00_0")
                self.assertEqual(env["MESA_VK_DEVICE_SELECT"], "1002:" + device[2:])
                limites = gerador.limites_placa(str(dev))
                self.assertEqual(limites["power_cap_w"], 100)
                self.assertIn("temp2_crit", limites["junction_fonte"])
                self.assertEqual(limites["junction_aprovacao_c"], 92)
                self.assertEqual(limites["junction_corte_c"], 105)
                row, _, _, _ = gerador.snapshot(str(dev))
                self.assertIsNone(row["temp_junction_c"])
                self.assertIsNone(row["fan_rpm"])
                log = (f"memtest_vulkan v0.5.0\nTesting 0: Bus=0x5:0 DevId={device}\n"
                       "total errors 0\nmemtest_vulkan: no any errors, testing PASSed.\n")
                self.assertTrue(seg.parse_vram_log(log, bdf, 72, True, device_id=device)["passou"])
                self.assertFalse(seg.parse_vram_log(log, "0000:06:00.0", 72, True, device_id=device)["passou"])
                self.assertFalse(seg.parse_vram_log(log, bdf, 72, True, device_id="0xffff")["passou"])
                self.assertTrue(seg.render_confirma_placa(f"Device ID {device} BDF {bdf}", bdf, device))
                self.assertFalse(seg.render_confirma_placa(f"Device ID {device} BDF 0000:06:00.0", bdf, device))
                self.assertFalse(seg.render_confirma_placa(f"llvmpipe {device} {bdf}", bdf, device))

    def test_duas_amd_exigem_bdf_e_nvidia_recusada(self):
        import tempfile
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as pasta, patch.dict(os.environ, {}, clear=True):
            _, drm, bdf = self.montar(pasta, 0, "0x73ff", "RX 6600")
            self.montar(pasta, 1, "0x7480", "RX 7600")
            with self.assertRaisesRegex(RuntimeError, "--bdf"):
                gerador.find_amdgpu_card(drm_root=str(drm))
            self.assertEqual(gerador.find_amdgpu_card(bdf, str(drm))["pci_bdf"], bdf)
            with self.assertRaisesRegex(RuntimeError, "--bdf"):
                gerador.find_amdgpu_card("0000:09:00.0", str(drm))
        with tempfile.TemporaryDirectory() as pasta, patch.dict(os.environ, {}, clear=True):
            _, drm, _ = self.montar(pasta, 0, "0x2684", "NVIDIA RTX", "0x10de", "nvidia")
            with self.assertRaisesRegex(RuntimeError, "NVIDIA/Intel ainda não"):
                gerador.find_amdgpu_card(drm_root=str(drm))

    def test_limite_ausente_fallback_e_limite_menor_aperta_corte(self):
        import tempfile
        with tempfile.TemporaryDirectory() as pasta:
            dev, _, _ = self.montar(pasta, 0, "0x67df", "Polaris", limites=False)
            limites = gerador.limites_placa(str(dev))
            self.assertEqual(limites["junction_aprovacao_c"], 92)
            self.assertIn("conservador", limites["junction_fonte"])
            (dev / "hwmon/hwmon0/temp2_crit").write_text("90000")
            limites = gerador.limites_placa(str(dev))
            self.assertEqual(limites["junction_corte_c"], 90)
            self.assertFalse(seg.pode_iniciar_carga(90, 90)[0])
            self.assertEqual(gerador.classificar_junction(90, 90, 90), "reprovado")
            estado = seg.novo_estado_termico()
            for i in range(5):
                seg.aplicar_leitura(estado, 90, i, 90)
            self.assertTrue(estado["corte"])
            (dev / "hwmon/hwmon0/power1_cap").unlink()
            self.assertIsNone(gerador.limites_placa(str(dev))["power_cap_w"])

    def test_rx6600_mantem_vereditos_com_limites_reais(self):
        import copy
        stress = gerador.empty_stress()
        stress.update(agregados={"delta_max_c": 18, "junction_max_c": 92},
                      vram_erros=0, vram_dispositivo_gpu=True, vram_codigo=72, vram_passou=True)
        kernel = {"readable": True, "ring_timeout": 0, "gpu_reset": 0, "incompleto": False}
        for junction in (70, 92, 92.1, 104.9, 105):
            for delta in (18, 19, 25, 26):
                stress["agregados"].update(delta_max_c=delta, junction_max_c=junction)
                original = gerador.avaliar(stress, kernel, True)
                novo = copy.deepcopy(stress)
                novo["limites"] = {"junction_aprovacao_c": 92, "junction_corte_c": 105,
                                   "junction_fonte": "temp2_crit=110; temp2_emergency=115"}
                atual = gerador.avaliar(novo, kernel, True)
                self.assertEqual(atual["geral"], original["geral"])
                self.assertEqual([c["status"] for c in atual["criterios"]],
                                 [c["status"] for c in original["criterios"]])
        nome = "AMD Radeon RX 6600 (RADV NAVI23)"
        log = f"Vendor ID:      0x1002\nDevice ID:      0x73FF\nDevice Name:    {nome}\n"
        self.assertEqual(gerador.avaliar_sonda_3d(log, True, "0000:05:00.0", "0x73ff", [nome]), "confirma")

    def test_vulkan_liga_nome_ao_device_e_bdf_completos(self):
        texto = """VkPhysicalDeviceProperties:
 vendorID = 0x1002
 deviceID = 0x7480
 deviceName = AMD Radeon RX 7600 (RADV NAVI33)
 pciDomain = 0
 pciBus = 5
 pciDevice = 0
 pciFunction = 0
VkPhysicalDeviceProperties:
 vendorID = 0x10005
 deviceID = 0
 deviceName = llvmpipe
"""
        nomes = seg.nomes_vulkan_confirmados(texto, "0000:05:00.0", "0x7480")
        self.assertEqual(nomes, ["AMD Radeon RX 7600 (RADV NAVI33)"])
        self.assertEqual(seg.nomes_vulkan_confirmados(texto, "0000:06:00.0", "0x7480"), [])
        self.assertEqual(seg.nomes_vulkan_confirmados(texto, "0000:05:00.0", "0x67df"), [])
        log = "Device Name: AMD Radeon RX 7600 (RADV NAVI33)"
        self.assertTrue(seg.render_confirma_placa(log, "0000:05:00.0", "0x7480", nomes))
        self.assertFalse(seg.render_confirma_placa(log, "0000:05:00.0", "0x7480", []))


class ConferenciaCodigoTest(unittest.TestCase):
    def test_kernel_json_e_html_compacto_com_details_sem_javascript(self):
        import json
        import tempfile
        from pathlib import Path
        texto = "2026-11-30T21:44:00-03:00 host kernel: Linux boot"
        with tempfile.TemporaryDirectory() as tmp:
            pasta = self._pacote(tmp)
            report = json.loads((pasta / "laudo.json").read_text())
            for erro, total in (("", 0), ("\n2026-12-01T01:00:00-03:00 host kernel: amdgpu 0000:05:00.0: GPU reset begin!", 1)):
                log = seg.juntar_kernel([{"ok": True, "texto": texto + erro, "fonte": "journalctl -k -b", "truncado": False}], "0000:05:00.0")
                report["log_amdgpu"] = log
                report["veredito"] = gerador.avaliar(gerador.empty_stress(), log, False)
                destino = Path(tmp) / str(total)
                destino.mkdir()
                gerador.write_outputs(report, str(destino), [])
                salvo = json.loads((destino / "laudo.json").read_text())["log_amdgpu"]
                self.assertEqual(salvo["total"], total)
                self.assertEqual(salvo["inicio_registro"], "2026-11-30T21:44:00-03:00")
                for vitrine in (False, True):
                    html = gerador.render_html(report, vitrine)
                    self.assertIn(f"<details><summary>{total} erros desde 30/11/2026 21:44</summary>", html)
                    for titulo in ("Tipo de erro", "Quantidade", "Primeira ocorrência", "Última ocorrência"):
                        self.assertIn(titulo, html)
                    self.assertNotIn("<script", html)
                    self.assertNotIn("sem problemas", html.lower())
                if total:
                    self.assertEqual(report["veredito"]["geral"], "reprovado")

    def test_serial_fontes_legiveis_e_ausencia_sem_inventar_etiqueta(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            dev = Path(tmp)
            self.assertEqual(gerador.read_serial(tmp), (None, None))
            (dev / "unique_id").write_text("UID-1234\n")
            self.assertEqual(gerador.read_serial(tmp), (None, "UID-1234"))
            (dev / "serial_number").write_text("SERIAL-ETIQUETA\n")
            self.assertEqual(gerador.read_serial(tmp), ("SERIAL-ETIQUETA", "UID-1234"))
            (dev / "serial_number").write_text("0x0\n")
            (dev / "board_info").write_text("type : cem\nserial_number : BOARD-123\n")
            self.assertEqual(gerador.read_serial(tmp)[0], "BOARD-123")
            (dev / "board_info").unlink()
            self.assertEqual(gerador.read_serial(tmp, "Capabilities: Device Serial Number 12-34-56-78")[0], "12-34-56-78")
            self.assertIsNone(gerador.read_serial(tmp, "Capabilities: <access denied>")[0])

    def test_serial_integro_no_pacote_mascarado_na_vitrine_e_codigo_recusa_troca(self):
        import hashlib
        import json
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            pasta = self._pacote(tmp)
            report = json.loads((pasta / "laudo.json").read_text())
            self.assertIn("não informado pela placa — anote o serial da etiqueta", gerador.render_html(report))
            report["ident"]["serial"] = "PLACA-SEGREDO-1A2B"
            report["ident"]["gpu_unique_id"] = "UID-PRIVADO"
            destino = Path(tmp) / "com-serial"
            destino.mkdir()
            paths = gerador.write_outputs(report, str(destino), [])
            self.assertEqual(json.loads((destino / "laudo.json").read_text())["ident"]["serial"], "PLACA-SEGREDO-1A2B")
            self.assertEqual(json.loads((destino / "manifest.json").read_text())["ident"]["serial"], "PLACA-SEGREDO-1A2B")
            self.assertIn("PLACA-SEGREDO-1A2B", (destino / "laudo.html").read_text())
            vitrine = (destino / "publico" / "laudo-vitrine.html").read_text()
            self.assertIn("•••• 1A2B", vitrine)
            for arq in (destino / "publico").rglob("*"):
                if arq.is_file():
                    self.assertNotIn("PLACA-SEGREDO", arq.read_text())
                    self.assertNotIn("UID-PRIVADO", arq.read_text())
            manifesto = destino / "manifest.json"
            original = manifesto.read_text()
            manifesto.write_text(original.replace("PLACA-SEGREDO-1A2B", "OUTRA-PLACA-1A2B"))
            with self.assertRaises(SystemExit):
                gerador.exigir_codigo(str(destino), paths["codigo"])
            manifesto.write_text(original)
            laudo = destino / "laudo.json"
            laudo.write_text(laudo.read_text().replace("PLACA-SEGREDO-1A2B", "OUTRA-PLACA-1A2B"))
            with self.assertRaises(SystemExit):
                gerador.exigir_codigo(str(destino), paths["codigo"])

    def test_firmware_explicado_no_json_e_nas_duas_paginas(self):
        import json
        import tempfile
        from pathlib import Path
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as tmp:
            dev = Path(tmp) / "device"
            dev.mkdir()
            (dev / "vbios_version").write_text("113-TESTE\n")
            with patch.object(gerador, "run_text", return_value=("", False)):
                ident = gerador.read_identity("card1", str(dev))
                self.assertEqual(ident["vbios_version"], "113-TESTE")
                (dev / "vbios_version").unlink()
                self.assertEqual(gerador.read_identity("card1", str(dev))["vbios_version"], "não lido")
            pasta = self._pacote(tmp)
            report = json.loads((pasta / "laudo.json").read_text())
            self.assertEqual(report["ident"]["firmware_nota"], gerador.FIRMWARE_NOTA)
            for vitrine in (False, True):
                html = gerador.render_html(report, vitrine)
                self.assertIn(gerador.FIRMWARE_NOTA, html)
                self.assertIn("113-VBIOS-EXEMPLO", html)
                report["ident"]["vbios_version"] = None
                self.assertIn("não lido", gerador.render_html(report, vitrine))
                report["ident"]["vbios_version"] = "113-VBIOS-EXEMPLO"

    def _pacote(self, tmp):
        from pathlib import Path

        ident = {
            "model": "VGA synthetic",
            "subsystem": "ASRock",
            "vendor_id": "0x1002",
            "device_id": "0x73ff",
            "revision": "c7",
            "subsystem_vendor": "0x1849",
            "subsystem_device": "0x5217",
            "vbios_version": "113-VBIOS-EXEMPLO",
            "serial": None,
            "gpu_unique_id": None,
            "pci_bdf": "0000:05:00.0",
            "vram_total_mib": 8176,
            "vram_vendor": "Micron",
            "link_speed_current": None,
            "link_width_current": None,
            "link_speed_max": None,
            "link_width_max": None,
            "driver": "amdgpu",
            "placa_confirmada": True,
        }
        stress = gerador.empty_stress()
        log_info = {
            "readable": False,
            "fonte": None,
            "ring_timeout": None,
            "gpu_reset": None,
            "linhas": [],
            "incompleto": True,
            "erro": "sem log",
        }
        report = gerador.build_report(
            ident,
            {"nota": "leitura sintética"},
            {},
            stress,
            log_info,
            gerador.empty_provenance(),
            [],
            None,
            False,
            {},
        )
        report["veredito"] = {
            "geral": "inconclusivo",
            "corte_seguranca": False,
            "criterios": [],
        }
        pasta = Path(tmp) / "laudo-medido"
        gerador.garantir_pasta_nova(str(pasta))
        gerador.write_outputs(report, str(pasta), [{"t_s": 0}])
        return pasta

    def test_codigo_sao_doze_hex_do_manifest_em_grupos(self):
        digest = "a1b2c3d4e5f6" + ("ab" * 26)
        self.assertEqual(len(digest), 64)
        self.assertEqual(gerador.codigo_de_digest(digest), "A1B2-C3D4-E5F6")
        self.assertEqual(gerador.normalizar_codigo("a1b2 c3d4 e5f6"), "A1B2-C3D4-E5F6")
        self.assertEqual(gerador.normalizar_codigo("A1B2-C3D4-E5F6"), "A1B2-C3D4-E5F6")
        with self.assertRaises(SystemExit):
            gerador.normalizar_codigo("A1B2-C3D4")
        banner = gerador.banner_codigo(digest, "A1B2-C3D4-E5F6")
        self.assertIn("A1B2-C3D4-E5F6", banner)
        self.assertIn(digest, banner)
        self.assertIn("Não é assinatura digital.", banner)
        self.assertGreater(banner.count("\n"), 8)

    def test_conferir_pasta_tar_e_anexar_para_se_o_codigo_nao_bate(self):
        import hashlib
        import io
        import json
        import shutil
        import tarfile
        import tempfile
        from contextlib import redirect_stdout
        from pathlib import Path

        tmp = Path(tempfile.mkdtemp())
        try:
            pasta = self._pacote(tmp)
            manifesto = json.loads((pasta / "manifest.json").read_text(encoding="utf-8"))
            nomes = [item["nome"] for item in manifesto["arquivos"]]
            self.assertNotIn("conferencia.txt", nomes)
            digest = hashlib.sha256((pasta / "manifest.json").read_bytes()).hexdigest()
            texto = (pasta / "conferencia.txt").read_text(encoding="utf-8")
            self.assertIn("sha256_manifest=" + digest, texto)
            codigo = gerador.codigo_de_digest(digest)
            self.assertIn("codigo=" + codigo, texto)

            buf = io.StringIO()
            with redirect_stdout(buf):
                saida = gerador.main(["--conferir", str(pasta), "--codigo", codigo.lower()])
            self.assertEqual(saida, 0)
            self.assertIn("O pacote confere com o código anotado.", buf.getvalue())
            self.assertIn(digest, buf.getvalue())

            with self.assertRaises(SystemExit) as errado:
                gerador.main(["--conferir", str(pasta), "--codigo", "0000-0000-0000"])
            self.assertIn("não bate", str(errado.exception))

            mentira = tmp / "laudo-mentira"
            shutil.copytree(pasta, mentira)
            (mentira / "conferencia.txt").write_text(
                "sha256_manifest=" + ("ab" * 32) + "\ncodigo=" + codigo + "\n",
                encoding="utf-8",
            )
            with self.assertRaises(SystemExit) as gravado:
                gerador.main(["--conferir", str(mentira), "--codigo", codigo])
            self.assertIn("não bate com o manifest", str(gravado.exception))

            sem_arquivo = tmp / "laudo-sem-arquivo"
            shutil.copytree(pasta, sem_arquivo)
            (sem_arquivo / "conferencia.txt").unlink()
            with redirect_stdout(io.StringIO()):
                self.assertEqual(
                    gerador.main([
                        "--conferir",
                        str(sem_arquivo),
                        "--codigo",
                        codigo.replace("-", " "),
                    ]),
                    0,
                )

            adulterado = tmp / "laudo-adulterado"
            shutil.copytree(pasta, adulterado)
            cru = (adulterado / "telemetria.csv").read_bytes()
            (adulterado / "telemetria.csv").write_bytes(cru + b"\n")
            with self.assertRaises(SystemExit) as sujo:
                gerador.main(["--conferir", str(adulterado), "--codigo", codigo])
            self.assertIn("não confere", str(sujo.exception))

            arquivo = tmp / "laudo-medido.tar.gz"
            with tarfile.open(arquivo, "w:gz") as tar:
                tar.add(pasta, arcname="laudo-medido")
            with redirect_stdout(io.StringIO()):
                self.assertEqual(
                    gerador.main(["--conferir", str(arquivo), "--codigo", codigo]),
                    0,
                )

            fora = tmp / "fora.txt"
            malicioso = tmp / "malicioso.tar.gz"
            with tarfile.open(malicioso, "w:gz") as tar:
                info = tarfile.TarInfo("../fora.txt")
                info.size = 1
                tar.addfile(info, io.BytesIO(b"x"))
            with self.assertRaises(SystemExit) as escapou:
                gerador.main(["--conferir", str(malicioso), "--codigo", codigo])
            self.assertIn("recusado", str(escapou.exception))
            self.assertFalse(fora.exists())

            fotos = tmp / "fotos"
            fotos.mkdir()
            fotos.joinpath("frente.jpg").write_bytes(b"\xff\xd8\xff\xd9")
            destino = tmp / "com-fotos"
            recusado = tmp / "nao-nasce"
            with self.assertRaises(SystemExit) as anexo:
                gerador.main([
                    "--anexar-fotos", str(arquivo),
                    "--fotos", str(fotos),
                    "--codigo", "FFFF-FFFF-FFFF",
                    "--saida", str(recusado),
                ])
            self.assertIn("não bate", str(anexo.exception))
            self.assertFalse(recusado.exists())

            buf_anexo = io.StringIO()
            with redirect_stdout(buf_anexo):
                self.assertEqual(
                    gerador.main([
                        "--anexar-fotos", str(arquivo),
                        "--fotos", str(fotos),
                        "--codigo", codigo,
                        "--saida", str(destino),
                    ]),
                    0,
                )
            self.assertTrue((destino / "manifest.json").is_file())
            self.assertIn("O código anotado confere com o pacote original.", buf_anexo.getvalue())
            self.assertIn("CÓDIGO DE CONFERÊNCIA", buf_anexo.getvalue())
            novo = hashlib.sha256((destino / "manifest.json").read_bytes()).hexdigest()
            self.assertIn(gerador.codigo_de_digest(novo), buf_anexo.getvalue())
            self.assertNotEqual(novo, digest)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class VendedorScriptTest(unittest.TestCase):
    def _texto(self):
        with open(os.path.join(HERE, "laudo-vendedor.sh"), encoding="utf-8") as handle:
            return handle.read()

    def _rodar(self, env_extra, args=()):
        env = os.environ.copy()
        env.pop("PYTHONHOME", None)
        env.pop("PYTHONPATH", None)
        env.pop("LD_LIBRARY_PATH", None)
        for chave in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
            env.pop(chave, None)
        env.update(env_extra)
        return subprocess.run(
            ["bash", os.path.join(HERE, "laudo-vendedor.sh"), *args],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_commit_fixo_e_hashes_publicados(self):
        import hashlib
        import re
        from pathlib import Path

        texto = self._texto()
        ref = re.search(r'^REF_GERADOR="([0-9a-f]{40})"', texto, re.M)
        gerar = re.search(r'^HASH_GERAR="([0-9a-f]{64})"', texto, re.M)
        seguranca = re.search(r'^HASH_SEGURANCA="([0-9a-f]{64})"', texto, re.M)
        self.assertIsNotNone(ref)
        self.assertIsNotNone(gerar)
        self.assertIsNotNone(seguranca)
        self.assertEqual(len(re.findall(r'^\s*HASH_GERAR="', texto, re.M)), 1)
        self.assertEqual(len(re.findall(r'^\s*HASH_SEGURANCA="', texto, re.M)), 1)
        self.assertNotIn("/feat/", texto)
        self.assertNotIn("add-apt-repository", texto)
        for linha in texto.splitlines():
            if "python" in linha and any(pedaço in linha for pedaço in ("sudo", "pkexec", "como_admin")):
                self.fail(linha)
        for linha in texto.splitlines():
            if "gerar_laudo_gpu.py" in linha and not linha.strip().startswith("#"):
                self.assertNotIn("--fotos", linha)
                self.assertNotIn("--proveniencia", linha)
        self.assertIn("--duracao-min 15", texto)
        self.assertIn("mostrar_codigo", texto)
        self.assertIn("Julianofg/meklaudo-laudo-linux/${REF_GERADOR}", texto)
        self.assertNotIn("github.com/Julianofg/meklaudo/", texto)
        self.assertNotIn("/linux/legacy-python", texto)
        pares = {
            "gerar_laudo_gpu.py": gerar.group(1),
            "laudo_seguranca.py": seguranca.group(1),
        }
        for nome, esperado in pares.items():
            self.assertEqual(
                hashlib.sha256(Path(HERE, nome).read_bytes()).hexdigest(),
                esperado,
                nome,
            )
        guia = Path(HERE, "RODAR-NO-UBUNTU.md").read_text(encoding="utf-8")
        digest = hashlib.sha256(Path(HERE, "laudo-vendedor.sh").read_bytes()).hexdigest()
        self.assertIn(digest, guia)
        self.assertIn("meklaudo-laudo-linux", guia)
        self.assertIn("preparar-publicacao.sh", guia)
        self.assertNotIn("laudo-vendedor-1", guia)
        self.assertIn("Não é assinatura digital", guia)

    def test_hash_errado_para_e_apaga_a_pasta(self):
        import shutil
        import tempfile
        from pathlib import Path

        tmp = Path(tempfile.mkdtemp())
        try:
            origem = tmp / "origem"
            origem.mkdir()
            for nome in ("gerar_laudo_gpu.py", "laudo_seguranca.py"):
                shutil.copy(os.path.join(HERE, nome), origem / nome)
            alvo = origem / "laudo_seguranca.py"
            alvo.write_bytes(alvo.read_bytes() + b"\n")
            marca = tmp / "tmp-path"
            python_marca = tmp / "python-chamado"
            bindir = tmp / "bin"
            bindir.mkdir()
            falso = bindir / "python3"
            falso.write_text(
                "#!/bin/sh\nprintf chamado > \"$LAUDO_PYTHON_MARCA\"\nexit 99\n",
                encoding="utf-8",
            )
            falso.chmod(0o755)
            env = os.environ.copy()
            proc = self._rodar({
                "LAUDO_VENDEDOR_BASE": str(origem),
                "LAUDO_VENDEDOR_SO_CONFERIR": "1",
                "LAUDO_VENDEDOR_MARCA": str(marca),
                "LAUDO_PYTHON_MARCA": str(python_marca),
                "PATH": str(bindir) + os.pathsep + env.get("PATH", ""),
            })
            texto = proc.stdout + proc.stderr
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("não confere", texto)
            self.assertIn("laudo_seguranca.py", texto)
            self.assertFalse(python_marca.exists())
            self.assertTrue(marca.is_file())
            pasta = marca.read_text(encoding="utf-8").strip()
            self.assertFalse(os.path.exists(pasta))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_pasta_local_e_servidor_local_conferem(self):
        import shutil
        import tempfile
        import threading
        from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
        from pathlib import Path

        tmp = Path(tempfile.mkdtemp())
        try:
            marca = tmp / "tmp-path"
            proc = self._rodar({
                "LAUDO_VENDEDOR_BASE": HERE,
                "LAUDO_VENDEDOR_SO_CONFERIR": "1",
                "LAUDO_VENDEDOR_MARCA": str(marca),
            })
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertIn("conferem com o commit", proc.stdout)
            pasta = marca.read_text(encoding="utf-8").strip()
            self.assertFalse(os.path.exists(pasta))

            class Silencioso(SimpleHTTPRequestHandler):
                def __init__(self, *args, **kwargs):
                    super().__init__(*args, directory=HERE, **kwargs)

                def log_message(self, formato, *args):
                    return

            servidor = ThreadingHTTPServer(("127.0.0.1", 0), Silencioso)
            porta = servidor.server_address[1]
            fio = threading.Thread(target=servidor.serve_forever, daemon=True)
            fio.start()
            try:
                marca_http = tmp / "tmp-http"
                remoto = self._rodar({
                    "LAUDO_VENDEDOR_BASE": f"http://127.0.0.1:{porta}",
                    "LAUDO_VENDEDOR_SO_CONFERIR": "1",
                    "LAUDO_VENDEDOR_MARCA": str(marca_http),
                })
            finally:
                servidor.shutdown()
                servidor.server_close()
            self.assertEqual(remoto.returncode, 0, remoto.stdout + remoto.stderr)
            self.assertIn("conferem com o commit", remoto.stdout)
            self.assertFalse(os.path.exists(marca_http.read_text(encoding="utf-8").strip()))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_empacota_so_o_laudo_e_mostra_o_codigo(self):
        import tarfile
        import tempfile
        from pathlib import Path

        tmp = Path(tempfile.mkdtemp())
        try:
            pasta = ConferenciaCodigoTest()._pacote(tmp)
            (pasta / "memtest-privado").mkdir()
            (pasta / "memtest-privado" / "memtest_vulkan").write_bytes(b"executavel")
            destino = tmp / "saida"
            proc = self._rodar({
                "LAUDO_VENDEDOR_SO_EMPACOTAR": "1",
                "LAUDO_VENDEDOR_PASTA": str(pasta),
                "LAUDO_VENDEDOR_DESTINO": str(destino),
                "LAUDO_VENDEDOR_BDF": "0000:05:00.0",
            })
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            arquivos = list(destino.glob("laudo-*-0000-05-00.0.tar.gz"))
            self.assertEqual(len(arquivos), 1)
            self.assertIn(str(arquivos[0]), proc.stdout)
            codigo = (pasta / "conferencia.txt").read_text(encoding="utf-8").split("codigo=", 1)[1].splitlines()[0]
            self.assertIn(codigo, proc.stdout)
            with tarfile.open(arquivos[0], "r:gz") as tar:
                nomes = tar.getnames()
            self.assertTrue(any(nome.endswith("/manifest.json") or nome == "manifest.json" for nome in nomes))
            self.assertTrue(any(nome.endswith("conferencia.txt") for nome in nomes))
            self.assertFalse(any("memtest" in nome or nome.endswith("gerar_laudo_gpu.py") for nome in nomes))
            gerador.conferir_comando(str(arquivos[0]), codigo)
            self.assertTrue((pasta / "manifest.json").is_file())
        finally:
            import shutil
            shutil.rmtree(tmp, ignore_errors=True)

    def test_conferencia_final_no_tar_preserva_medicao_e_recusa_codigo_errado(self):
        import io
        import shutil
        import tarfile
        import tempfile
        from contextlib import redirect_stdout
        from pathlib import Path

        def pacote_com_executavel(tmp):
            pasta = ConferenciaCodigoTest()._pacote(tmp)
            privado = pasta / "memtest-privado"
            privado.mkdir()
            (privado / "memtest_vulkan").write_bytes(b"executavel")
            (privado / "memtest_vulkan.log").write_text("log de trabalho\n", encoding="utf-8")
            return pasta

        tmp = Path(tempfile.mkdtemp())
        try:
            pasta = pacote_com_executavel(tmp)
            destino = tmp / "saida"
            proc = self._rodar({
                "LAUDO_VENDEDOR_SO_EMPACOTAR": "1",
                "LAUDO_VENDEDOR_PASTA": str(pasta),
                "LAUDO_VENDEDOR_DESTINO": str(destino),
                "LAUDO_VENDEDOR_BDF": "0000:05:00.0",
            })
            texto = proc.stdout + proc.stderr
            self.assertEqual(proc.returncode, 0, texto)
            self.assertNotIn("NAO CONFERIDO", texto)
            self.assertNotIn("Apaguei", texto)
            arquivos = list(destino.glob("laudo-*-0000-05-00.0.tar.gz"))
            self.assertEqual(len(arquivos), 1, texto)
            self.assertFalse(list(destino.glob("*NAO-CONFERIDO*")))
            codigo = (pasta / "conferencia.txt").read_text(encoding="utf-8").split("codigo=", 1)[1].splitlines()[0]
            self.assertIn(codigo, texto)
            with tarfile.open(arquivos[0], "r:gz") as tar:
                nomes = tar.getnames()
            self.assertTrue(any(nome.endswith("manifest.json") for nome in nomes))
            self.assertFalse(any("memtest" in nome for nome in nomes))
            buf = io.StringIO()
            with redirect_stdout(buf):
                self.assertEqual(gerador.main(["--conferir", str(arquivos[0]), "--codigo", codigo]), 0)
            self.assertIn("O pacote confere com o código anotado.", buf.getvalue())
            with self.assertRaises(SystemExit) as errado:
                gerador.main(["--conferir", str(arquivos[0]), "--codigo", "0000-0000-0000"])
            self.assertIn("não bate", str(errado.exception))

            falha = tmp / "falha"
            bindir = tmp / "bin"
            bindir.mkdir()
            real = shutil.which("python3")
            (bindir / "python3").write_text(
                "#!/bin/sh\n"
                "for a in \"$@\"; do\n"
                "  case \"$a\" in *.tar.gz) printf '%s\\n' 'conferência recusada de propósito' >&2; exit 1 ;; esac\n"
                "done\n"
                "exec \"$PYTHON_REAL\" \"$@\"\n",
                encoding="utf-8",
            )
            (bindir / "python3").chmod(0o755)
            pasta_falha = pacote_com_executavel(tmp / "origem-falha")
            proc_falha = self._rodar({
                "LAUDO_VENDEDOR_SO_EMPACOTAR": "1",
                "LAUDO_VENDEDOR_PASTA": str(pasta_falha),
                "LAUDO_VENDEDOR_DESTINO": str(falha),
                "LAUDO_VENDEDOR_BDF": "0000:05:00.0",
                "PYTHON_REAL": real,
                "PATH": str(bindir) + os.pathsep + os.environ.get("PATH", ""),
            })
            relato = proc_falha.stdout + proc_falha.stderr
            self.assertNotEqual(proc_falha.returncode, 0, relato)
            self.assertIn("Não aceite", relato)
            self.assertIn("Não é aprovação", relato)
            self.assertNotIn("Apaguei", relato)
            preservados = list(falha.glob("*.NAO-CONFERIDO.tar.gz"))
            self.assertEqual(len(preservados), 1, relato)
            self.assertEqual(list(falha.glob("laudo-*-0000-05-00.0.tar.gz")), [])
            motivo = Path(str(preservados[0]) + ".motivo.txt")
            self.assertTrue(motivo.is_file(), relato)
            explicacao = motivo.read_text(encoding="utf-8")
            self.assertIn("Não aceite", explicacao)
            self.assertIn("Não é aprovação", explicacao)
            self.assertIn("conferência recusada de propósito", explicacao)
            with tarfile.open(preservados[0], "r:gz") as tar:
                nomes_falha = tar.getnames()
            self.assertTrue(any(nome.endswith("manifest.json") for nome in nomes_falha))
            self.assertFalse(any("memtest" in nome for nome in nomes_falha))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class RevisaoAdversarialTest(unittest.TestCase):
    def test_02_nome_duplicado_nao_identifica_placa(self):
        bloco = "VkPhysicalDeviceProperties:\n vendorID = 0x1002\n deviceID = 0x73ff\n deviceName = AMD igual\n pciDomain = 0\n pciBus = {}\n pciDevice = 0\n pciFunction = 0\n"
        nomes = seg.nomes_vulkan_confirmados(bloco.format(5) + bloco.format(6), "0000:05:00.0", "0x73ff")
        self.assertFalse(seg.render_confirma_placa("Device Name: AMD igual", "0000:05:00.0", "0x73ff", nomes))
        self.assertTrue(seg.render_confirma_placa("device 0x73ff BDF 0000:05:00.0", "0000:05:00.0", "0x73ff", nomes))

    def test_03_teto_reduzido_ausente_ou_mutavel_nao_aprova(self):
        forte = {"gpu_busy_percent": 99, "power_avg_w": 95, "power_cap_w": 100, "power_cap_default_w": 100}
        self.assertTrue(gerador.carga_termica_suficiente([forte] * 10))
        self.assertFalse(gerador.carga_termica_suficiente([dict(forte, power_avg_w=9.5, power_cap_w=10)] * 10))
        self.assertFalse(gerador.carga_termica_suficiente([dict(forte, power_cap_default_w=None)] * 10))
        self.assertFalse(gerador.carga_termica_suficiente([forte] + [dict(forte, power_cap_w=10, power_avg_w=9.5)] * 9))

    def test_04_sinais_externos_nao_sao_parada_do_supervisor(self):
        marcas = list(range(60, 901, 60))
        for codigo in (-2, 130, -9, -15):
            self.assertEqual(seg.classificar_janela_3d(900, 899, marcas, codigo), "inconclusivo")

    def test_05_fotos_exigem_codigo_e_conferencia_integra(self):
        import tempfile
        from unittest.mock import patch
        with patch.object(gerador, "abrir_pacote") as abrir:
            with self.assertRaisesRegex(SystemExit, "--codigo"):
                gerador.anexar_fotos("origem", "fotos", "saida")
            abrir.assert_not_called()
        with tempfile.TemporaryDirectory() as tmp:
            pasta = ConferenciaCodigoTest()._pacote(tmp)
            digest, _ = seg.sha256_arquivo(str(pasta / "manifest.json"))
            codigo = gerador.codigo_de_digest(digest)
            (pasta / "conferencia.txt").write_text("sha256_manifest=" + digest + "\ncodigo=ERRADO\n")
            with self.assertRaises(SystemExit):
                gerador.exigir_codigo(str(pasta), codigo)

    def test_06_recusa_extras_e_nao_empacota_executaveis(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            pasta = ConferenciaCodigoTest()._pacote(tmp)
            (pasta / "extra").write_bytes(b"surpresa")
            with self.assertRaises(SystemExit):
                gerador.conferir_pacote_laudo(str(pasta))

    def test_07_interrupcao_remove_pacote_parcial(self):
        import tempfile, signal, time
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            bin_dir = tmp / "bin"
            bin_dir.mkdir()
            falso = bin_dir / "python3"
            falso.write_text("#!/bin/bash\nprintf parcial > \"${@: -2:1}\"\nprintf pronto > \"$MARCA_TESTE\"\nexec sleep 20\n")
            falso.chmod(0o755)
            pasta = ConferenciaCodigoTest()._pacote(tmp)
            for sinal in (signal.SIGINT, signal.SIGTERM):
                destino = tmp / str(sinal)
                marca = tmp / "pronto"
                marca.unlink(missing_ok=True)
                env = dict(os.environ, PATH=str(bin_dir) + ":" + os.environ["PATH"], MARCA_TESTE=str(marca),
                           LAUDO_VENDEDOR_SO_EMPACOTAR="1", LAUDO_VENDEDOR_PASTA=str(pasta), LAUDO_VENDEDOR_DESTINO=str(destino))
                proc = subprocess.Popen(["bash", os.path.join(HERE, "laudo-vendedor.sh")], env=env,
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)
                try:
                    prazo = time.monotonic() + 3
                    while not marca.exists() and time.monotonic() < prazo:
                        time.sleep(0.02)
                    self.assertTrue(marca.exists())
                    proc.send_signal(sinal)
                    out, err = proc.communicate(timeout=3)
                    self.assertNotEqual(proc.returncode, 0)
                    self.assertFalse(list(destino.glob("*.parcial")))
                    self.assertIn("interrompido", (out + err).lower())
                    self.assertTrue((destino / "interrompido.txt").is_file())
                finally:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    proc.communicate()

    def test_08_journal_sem_acesso_nao_invoca_sudo(self):
        from unittest.mock import patch
        with patch.object(gerador, "run_text", return_value=("acesso negado", False)) as rodar:
            leitura = gerador.ler_kernel()
        self.assertFalse(leitura["ok"])
        self.assertTrue(all(c.args[0][0] != "sudo" for c in rodar.call_args_list))
        self.assertFalse(seg.juntar_kernel([leitura], "0000:05:00.0")["readable"])

    def test_09_curl_ausente_explica_instalacao_e_download_tem_prazo(self):
        import tempfile, shutil
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            for nome in ("bash", "id", "mktemp", "chmod", "rm", "sha256sum"):
                Path(tmp, nome).symlink_to(shutil.which(nome))
            proc = VendedorScriptTest()._rodar({"PATH": tmp, "LAUDO_VENDEDOR_SO_CONFERIR": "1"})
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("sudo apt-get install -y curl ca-certificates", proc.stdout + proc.stderr)
        texto = VendedorScriptTest()._texto()
        for linha in texto.splitlines():
            if "executar_interrompivel curl " in linha:
                self.assertIn("--connect-timeout", linha)
                self.assertIn("--max-time", linha)

    def test_10_entrada_confere_hash_antes_de_executar(self):
        from pathlib import Path
        import hashlib, re, tempfile
        digest = hashlib.sha256(Path(HERE, "laudo-vendedor.sh").read_bytes()).hexdigest()
        for nome in ("README.md", "RODAR-NO-UBUNTU.md"):
            texto = Path(HERE, nome).read_text()
            linha = "echo '" + digest + "  laudo-vendedor.sh' | sha256sum -c - && bash laudo-vendedor.sh"
            self.assertIn(linha, texto)
            with tempfile.TemporaryDirectory() as tmp:
                Path(tmp, "laudo-vendedor.sh").write_text("touch executado\n")
                proc = subprocess.run(["bash", "-c", linha], cwd=tmp, capture_output=True)
                self.assertNotEqual(proc.returncode, 0)
                self.assertFalse(Path(tmp, "executado").exists())

    def test_12_memtest_grava_o_log_na_pasta_de_trabalho(self):
        import inspect
        import shutil
        import tempfile
        from pathlib import Path

        fonte = inspect.getsource(gerador.stress_run)
        self.assertIn("cwd=os.path.dirname(binario)", fonte)
        trabalho = Path(tempfile.mkdtemp())
        vendedor = Path(tempfile.mkdtemp())
        antes = None
        origem = Path.cwd()
        solto = origem / "memtest_vulkan.log"
        if solto.exists():
            antes = (solto.stat().st_mtime_ns, solto.stat().st_size)
        try:
            os.chdir(vendedor)
            log = trabalho / "estresse-vram.log"
            grupo = gerador._spawn(
                [sys.executable, "-c", "open('memtest_vulkan.log','w',encoding='utf-8').write('log\\n')"],
                str(log),
                os.environ.copy(),
                cwd=str(trabalho),
            )
            codigo = grupo.proc.wait(timeout=5)
            gerador._fechar_log(grupo)
            self.assertEqual(codigo, 0)
            self.assertEqual((trabalho / "memtest_vulkan.log").read_text(encoding="utf-8"), "log\n")
            self.assertFalse((vendedor / "memtest_vulkan.log").exists())
            if antes is None:
                self.assertFalse(solto.exists())
            else:
                self.assertEqual((solto.stat().st_mtime_ns, solto.stat().st_size), antes)
        finally:
            os.chdir(origem)
            shutil.rmtree(trabalho, ignore_errors=True)
            shutil.rmtree(vendedor, ignore_errors=True)

    def test_11_guia_sem_preparacao_na_secao_vendedor_e_limites_honestos(self):
        from pathlib import Path
        guia = Path(HERE, "RODAR-NO-UBUNTU.md").read_text()
        vendedor = guia.split("## Laudo no computador do vendedor", 1)[1].split("## 1.", 1)[0]
        self.assertNotIn("COMMIT_DO_SCRIPT", vendedor)
        self.assertNotIn("quarenta zeros", vendedor)
        self.assertNotIn("Esse commit público ainda não existe", vendedor)
        self.assertNotIn("COMMIT_DO_SCRIPT", VendedorScriptTest()._texto())
        self.assertIn("medição supervisionada", guia)
        self.assertIn("pixels", guia)

    def test_04_rodada_normal_reinicia_mas_crash_intermediario_fica_registrado(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        relogio = SimpleNamespace(t=0.0)
        def grupo(fim, codigo):
            proc = SimpleNamespace(poll=lambda: codigo if relogio.t >= fim else None)
            return SimpleNamespace(proc=proc, fim=fim)
        primeira, segunda = grupo(6, 0), grupo(12, 139)
        with patch.object(seg.time, "monotonic", side_effect=lambda: relogio.t), \
             patch.object(seg.time, "sleep", side_effect=lambda dt: setattr(relogio, "t", relogio.t + dt)), \
             patch.object(seg, "grupo_vivo", side_effect=lambda g: relogio.t < g.fim), \
             patch.object(seg, "encerrar_grupos"):
            estado, _, _ = seg.vigiar(lambda: 50, [primeira], 900,
                    grupo_3d=primeira, religar_3d=lambda: segunda, validar_rodada=lambda g: g is primeira)
        self.assertTrue(estado["falha_3d"])
        self.assertEqual([r["codigo"] for r in estado["rodadas_3d"]], [0, 139])
        self.assertEqual([r["causa"] for r in estado["rodadas_3d"]], ["normal com Score", "inesperada"])

    def test_01_laudo_curto_nao_herda_selo(self):
        forte = {"gpu_busy_percent": 99, "power_avg_w": 95, "power_cap_w": 100, "power_cap_default_w": 100}
        stress = gerador.empty_stress()
        stress.update(janela_ok=True, motivo=None, duracao_pedida_s=10, sob_carga_s=9.5, cobertura=1,
                      amostras=[forte], agregados={"delta_max_c": 5, "junction_max_c": 45},
                      ferramenta_vram="memtest", vram_erros=0, vram_dispositivo_gpu=True, vram_passou=True, vram_codigo=0)
        report = gerador.build_report({"placa_confirmada": True}, {}, {}, stress,
            {"readable": True, "ring_timeout": 0, "gpu_reset": 0}, {}, [], None, False, {})
        self.assertEqual(report["veredito"]["geral"], "inconclusivo")

    def test_01_duracao_minima_e_cobertura_absoluta(self):
        self.assertFalse(seg.janela_valida(10, 9.5, 1))
        self.assertFalse(seg.janela_valida(900, 809, 1))
        self.assertTrue(seg.janela_valida(900, 850, 1))
        self.assertEqual(seg.classificar_janela_3d(10, 9.5, [5], 0), "inconclusivo")


if __name__ == "__main__":
    unittest.main()
