import json
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import gerar_laudo_gpu as g
import test_laudo_gpu


class PrivacidadeTest(unittest.TestCase):
    def test_pacote_sem_identidade_local_e_conferencia_preservada(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(g.platform, 'node', return_value='PC-VENDEDOR'):
            source = test_laudo_gpu.ConferenciaCodigoTest()._pacote(tmp)
            report = json.loads((source / 'laudo.json').read_text())
            self.assertNotIn('hostname', report['meta'])
            report['meta'].update(hostname='PC-VENDEDOR', proveniencia_arquivo='/home/vendedor/prova.json')
            report['log_amdgpu']['linhas'] = ['PC-VENDEDOR kernel: amdgpu reset /home/vendedor/log 192.168.1.4 aa:bb:cc:dd:ee:ff 2001:db8::1']
            target = Path(tmp) / 'limpo'
            target.mkdir()
            (target / 'estresse-3d.log').write_text('PC-VENDEDOR /home/vendedor/bin /mnt/disco/test 192.168.1.4 aa:bb:cc:dd:ee:ff')
            paths = g.write_outputs(report, str(target), [])
            archive = Path(tmp) / 'pacote.tar.gz'
            g.empacotar_laudo(str(target), str(archive), 'laudo')
            with tarfile.open(archive) as tar:
                for item in tar:
                    self.assertEqual((item.uid, item.gid, item.uname, item.gname, item.mtime), (0, 0, '', '', 0))
                    text = tar.extractfile(item).read().decode()
                    for secret in ('PC-VENDEDOR', '/home/', '/mnt/', '192.168.1.4', 'aa:bb:cc:dd:ee:ff', '2001:db8::1', 'hostname', 'proveniencia_arquivo'):
                        self.assertNotIn(secret, text)
            self.assertEqual(g.conferir_comando(str(archive), paths['codigo']), 0)

    def test_cabecalhos_anonimos_e_gzip_estavel(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = test_laudo_gpu.ConferenciaCodigoTest()._pacote(tmp)
            first = Path(tmp) / 'primeiro.tar.gz'
            second = Path(tmp) / 'segundo.tar.gz'
            g.empacotar_laudo(str(source), str(first), 'laudo')
            for path in source.rglob('*'):
                if path.is_file():
                    import os
                    os.utime(path, (123456, 123456))
            g.empacotar_laudo(str(source), str(second), 'laudo')
            with tarfile.open(first) as tar:
                for item in tar:
                    self.assertEqual((item.uid, item.gid, item.uname, item.gname, item.mtime), (0, 0, '', '', 0))
            self.assertEqual(first.read_bytes(), second.read_bytes())

    def test_log_preserva_erro_e_identidade_da_gpu(self):
        with patch.object(g.platform, 'node', return_value='PC-VENDEDOR.rede'), patch.object(g.getpass, 'getuser', return_value='vendedor'):
            value = g.dados_sem_identidade_local({'linhas': ['PC-VENDEDOR vendedor amdgpu 0000:05:00.0: GPU reset 192.168.1.4 aa:bb:cc:dd:ee:ff'], 'serial': 'aa:bb:cc:dd:ee:ff'})
            self.assertEqual(value['linhas'], ['[local] [local] amdgpu 0000:05:00.0: GPU reset [IP] [MAC]'])
            self.assertEqual(value['serial'], 'aa:bb:cc:dd:ee:ff')
