"""PUTs reais em loopback; medição sintética, sem carga de GPU."""
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = Path(__file__).resolve().parent


class EnvioVendedorTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.events = []
        self.status = 200
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def do_PUT(self):
                body = self.rfile.read(int(self.headers['Content-Length']))
                owner.events.append((self.path, body, (owner.root / 'carga').exists()))
                self.send_response(owner.status)
                if owner.status == 302:
                    self.send_header('Location', '/nao-seguir')
                self.end_headers()
            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.close_server)
        self.url = 'http://127.0.0.1:' + str(self.server.server_port)

    def close_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def run_flow(self, variables=True, verdict='inconclusivo', serial='SERIAL-TESTE'):
        # Exercita as funções do launcher; somente a leitura de hardware é substituída.
        text = (HERE / 'laudo-vendedor.sh').read_text()
        prefix = text.split('if [ "${LAUDO_VENDEDOR_SO_EMPACOTAR:-}"', 1)[0]
        fixture = self.root / 'fixture.py'
        fixture.write_text((HERE / 'gerar_laudo_gpu.py').read_text() + '\n'
                           'def find_amdgpu_card(bdf=None):\n'
                           '    return {"card_path": "card-test", "dev_path": "dev-test"}\n'
                           'def read_identity(*args):\n'
                           f'    return {{"model": "AMD teste", "pci_bdf": "0000:05:00.0", "vbios_version": "113-TESTE", "serial": {serial!r}, "hostname": "NAO-ENVIAR", "gpu_unique_id": "NAO-ENVIAR"}}\n')
        harness = self.root / 'fluxo.sh'
        harness.write_text(prefix + '''
cp -- "$FIXTURE" "$TMP/gerar_laudo_gpu.py"
cp -- "$ORIGEM/laudo_seguranca.py" "$TMP/"
enviar_inicio
touch "$MARCA_CARGA"
# Mesmo gerador e fixture sintética já usados pela suíte, sem estresse.
env -u PYTHONHOME -u PYTHONPATH -u LD_LIBRARY_PATH python3 - "$ORIGEM" "$TRABALHO" "$VEREDITO" <<'GERAR'
import sys
sys.path.insert(0, sys.argv[1])
import gerar_laudo_gpu as g
from test_laudo_gpu import ConferenciaCodigoTest
from pathlib import Path
import json
pasta = ConferenciaCodigoTest()._pacote(sys.argv[2])
report = json.loads((pasta / 'laudo.json').read_text())
report['veredito']['geral'] = sys.argv[3]
import shutil
shutil.rmtree(pasta)
g.garantir_pasta_nova(str(pasta))
g.write_outputs(report, str(pasta), [{'t_s': 0}])
(pasta / 'foto-privada.jpg').write_bytes(b'PRIVADO')
(pasta / 'proveniencia.json').write_text('PRIVADO')
GERAR
empacotar "$TRABALHO/laudo-medido" "$DESTINO" "0000:05:00.0"
''')
        env = {k: v for k, v in os.environ.items()
               if not k.startswith('LAUDO_') and k not in ('PYTHONHOME', 'PYTHONPATH', 'LD_LIBRARY_PATH')}
        env.update(ORIGEM=str(HERE), FIXTURE=str(fixture), TRABALHO=str(self.root),
                   MARCA_CARGA=str(self.root / 'carga'), VEREDITO=verdict,
                   LAUDO_VENDEDOR_DESTINO=str(self.root / 'saida'))
        if variables:
            env.update(LAUDO_ENVIO_INICIO=self.url + '/inicio.json',
                       LAUDO_ENVIO_ARQUIVO=self.url + '/laudo.tar.gz', LAUDO_ENVIO_TESTE_LOCAL='1')
        return subprocess.run(['bash', str(harness)], env=env, capture_output=True, text=True, timeout=90)

    def test_inicio_antes_da_carga_e_pacote_inconclusivo_no_fim(self):
        proc = self.run_flow()
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual([(p, carga) for p, _, carga in self.events],
                         [('/inicio.json', False), ('/laudo.tar.gz', True)])
        start = json.loads(self.events[0][1])
        self.assertEqual(set(start), {'horario', 'modelo', 'bdf', 'vbios', 'serial', 'gerador_commit', 'tentativa'})
        self.assertEqual(start['serial'], 'SERIAL-TESTE')
        self.assertEqual(start['tentativa'], 1)
        self.assertRegex(start['gerador_commit'], r'^[0-9a-f]{40}$')
        self.assertEqual(start['modelo'], 'AMD teste')
        self.assertEqual(start['bdf'], '0000:05:00.0')
        self.assertEqual(start['vbios'], '113-TESTE')
        from datetime import datetime
        self.assertIsNotNone(datetime.fromisoformat(start['horario']).tzinfo)
        archive, = (self.root / 'saida').glob('*.tar.gz')
        self.assertEqual(archive.read_bytes(), self.events[1][1])
        with tarfile.open(fileobj=io.BytesIO(self.events[1][1])) as tar:
            self.assertFalse(any('foto-privada' in n or n.endswith('/proveniencia.json') for n in tar.getnames()))
        self.assertIn('Laudo enviado ao comprador', proc.stdout)

    def test_reprovado_tambem_e_enviado_sem_serial_inventado(self):
        proc = self.run_flow(verdict='reprovado', serial=None)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(len(self.events), 2)
        self.assertNotIn('serial', json.loads(self.events[0][1]))
        with tarfile.open(fileobj=io.BytesIO(self.events[1][1])) as tar:
            report, = [n for n in tar.getnames() if n.endswith('/laudo.json')]
            self.assertEqual(json.load(tar.extractfile(report))['veredito']['geral'], 'reprovado')

    def test_falhas_put_nao_derrubam_laudo(self):
        self.status = 403  # Não transitório; ainda exercita --retry-all-errors.
        proc = self.run_flow()
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        archive, = (self.root / 'saida').glob('*.tar.gz')
        self.assertIn('Não consegui enviar o início', proc.stdout)
        self.assertIn('Envie manualmente ao comprador', proc.stdout)
        self.assertIn(str(archive), proc.stdout)
        self.assertNotIn('Laudo enviado ao comprador', proc.stdout)
        self.assertNotIn(self.url, proc.stdout + proc.stderr)
        self.assertEqual({p for p, _, _ in self.events}, {'/inicio.json', '/laudo.tar.gz'})
        self.assertEqual(len(self.events), 8)  # Inicial + três retries por arquivo.

    def test_redirecionamento_nao_e_seguido_nem_conta_como_envio(self):
        self.status = 302
        proc = self.run_flow()
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual([p for p, _, _ in self.events], ['/inicio.json', '/laudo.tar.gz'])
        self.assertIn('Envie manualmente ao comprador', proc.stdout)
        self.assertNotIn('Laudo enviado ao comprador', proc.stdout)

    def test_tentativa_local_persistente(self):
        destino = self.root / 'saida'
        destino.mkdir()
        (destino / '.tentativas-envio').write_text('7')
        proc = self.run_flow()
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(json.loads(self.events[0][1])['tentativa'], 8)
        self.assertEqual((destino / '.tentativas-envio').read_text(), '8')

    def test_sem_variaveis_nada_enviado(self):
        proc = self.run_flow(variables=False)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(self.events, [])
        self.assertNotIn('comprador', proc.stdout)
        self.assertFalse((self.root / 'saida/.tentativas-envio').exists())

    def test_chamada_inicio_precede_preparo_e_carga(self):
        text = (HERE / 'laudo-vendedor.sh').read_text()
        main = text.split('\nconferir_baixado\n', 1)[1]
        self.assertLess(main.index('\nenviar_inicio\n'), main.index('info "1. Programas"'))
        self.assertLess(main.index('\nenviar_inicio\n'), main.index('--duracao-min 15'))

    def test_sem_carga_nao_prepara_estresse_nem_envia_aprovacao(self):
        # Gerador de teste sem acesso à placa. O caminho normal para no apt falso.
        script = (HERE / 'laudo-vendedor.sh').read_text()
        generator = self.root / 'gerar_laudo_gpu.py'
        generator.write_text('''import sys, pathlib, json
assert "--sem-estresse" in sys.argv and "--duracao-min" not in sys.argv
out = pathlib.Path(sys.argv[sys.argv.index("--saida")+1])
out.mkdir()
(out / "laudo.json").write_text(json.dumps({"veredito": {"geral": "aprovado"}}))
''')
        real = hashlib.sha256((HERE / generator.name).read_bytes()).hexdigest()
        script = script.replace(real, hashlib.sha256(generator.read_bytes()).hexdigest())
        (self.root / 'laudo_seguranca.py').symlink_to(HERE / 'laudo_seguranca.py')
        for name in ('apt-get', 'dpkg-query', 'sudo', 'pkexec', 'curl'):
            stub = self.root / name
            stub.write_text('#!/bin/sh\ntouch "$LAUDO_VENDEDOR_BASE/preparo"\nexit 1\n')
            stub.chmod(0o700)
        env = {k: v for k, v in os.environ.items() if not k.startswith('LAUDO_')}
        env.update(LAUDO_VENDEDOR_BASE=str(self.root), LAUDO_VENDEDOR_SEM_CARGA='1',
                   PATH=str(self.root) + ':' + env['PATH'])
        proc = subprocess.run(['bash', '-c', script], env=env, capture_output=True, text=True, timeout=10)
        self.assertFalse((self.root / 'preparo').exists())
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn('exige veredito inconclusivo', proc.stderr)
