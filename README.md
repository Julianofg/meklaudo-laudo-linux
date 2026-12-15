# Gerador legado de laudo de GPU no Linux

Gerador Python 3 do laudo de GPU AMD (`amdgpu`) no Ubuntu. Mede identificação PCI, sensores, carga 3D e memória de vídeo, e grava HTML, JSON, CSV e um manifest SHA-256. O que não existe no sistema sai como «não disponível».

## Como executar no Ubuntu

No computador do vendedor, sem clonar o repositório e sem fotos:

```sh
curl --connect-timeout 15 --max-time 120 -fsSL -o laudo-vendedor.sh \
  https://raw.githubusercontent.com/Julianofg/meklaudo-laudo-linux/3248a0fcc49cd23ae91535db93f0b1255a3a7220/laudo-vendedor.sh && \
echo '9944857bd35681d0ac927b37551b6a12079abee9bde32c245cbc85cce488585a  laudo-vendedor.sh' | sha256sum -c - && bash laudo-vendedor.sh
```

O caminho com o repositório clonado, na pasta deste arquivo:

```sh
bash laudo-rx6600.sh
```

Se a conferência passar, o próprio comando diz para rodar `bash laudo-rx6600.sh --laudo`. Isso refaz a conferência e só então liga a carga de 15 minutos. O passo a passo está em [RODAR-NO-UBUNTU.md](RODAR-NO-UBUNTU.md). O comando longo, se for chamar o gerador à mão:

```sh
python3 gerar_laudo_gpu.py \
  --duracao-min 15 \
  --memtest-tar "$HOME/memtest_vulkan-v0.5.0_DesktopLinux_X86_64.tar.xz" \
  --proveniencia ~/proveniencia.json \
  --fotos ~/fotos-rx6600
```

A saída vai para uma pasta nova em `~/laudos-meklaudo/<data-hora>/` (permissão 0700): `laudo.html`, `laudo.json`, `telemetria.csv`, `manifest.json` e `publico/laudo-vitrine.html`. Não há PDF nesta versão. Sensor ausente aparece como «não disponível». O gerador recusa root e recusa uma pasta que já existe.

Para conferir os critérios sem ler hardware:

```sh
python3 gerar_laudo_gpu.py --verificar
```

A evidência antiga de uma máquina específica não entra neste repositório.

## O que o script coleta

| Fonte | Dados |
| --- | --- |
| `lspci -vv` e sysfs PCI | Modelo, subsistema, IDs, VBIOS, serial se o sysfs expuser, link PCIe negociado e máximo. |
| `/sys/class/drm/card*/device/hwmon` | Edge, junction/hotspot e memória só quando o arquivo de rótulo diz isso; potência, ventoinha, PWM. |
| `pp_dpm_sclk` e `pp_dpm_mclk` | Tabelas de clock e o nível marcado como ativo. |
| `vkmark` (headless ou KMS) e `glmark2-drm`, mesmo sem monitor, mais `memtest_vulkan` v0.5.0 | Carga com duração configurável (padrão 15 min). A 3D precisa seguir viva e avançar a cada janela de 60 s, por 90% do tempo. Antes da carga, `--autoteste-linux` confere o servidor sem ligar a placa. |
| amostra de 1 Hz durante a carga | CSV e gráficos SVG de temperatura, clock e potência. |
| `journalctl -k -b` (dmesg só por último, marcado incompleto) | Linhas amdgpu com ring timeout ou GPU reset. |
| JSON de procedência e pasta de fotos | Declaração do vendedor. A vitrine só publica nota presente, caixa, mineração e as fotos de frente, verso e caixa. |

## O que estava fraco nesse protótipo

- O HTML cravava «APROVADA — USO LEVE CERTIFICADO» sem olhar os números.
- Nome comercial único, «Stock», «Sem Overclock», «100% Íntegro» e clock máximo 2750 MHz estavam escritos no HTML, não na coleta.
- O card de ventoinha repetia «0 RPM» mesmo quando o valor viesse de outro campo.
- Se o VRM faltasse, o HTML caía em 40 °C e 41 °C.
- O dia do sysstat ganhava mês e ano fixos (`/11/2026`).
- As «~120 h» de GPU são a carga de uma sessão vezes as horas ligadas do host. Não é um contador da placa.
- Não havia estresse, teste de VRAM, log de ring timeout / GPU reset, serial, `pp_dpm_*`, link máximo, fotos nem procedência.

## Limites desta versão

O veredito só fica aprovado com os quatro critérios medidos na carga (delta, junction, VRAM com 0 erros, log amdgpu sem ring timeout nem GPU reset). Faltou dado: inconclusivo. O SHA-256 do manifest confere os arquivos; não autentica quem rodou o script. No fim, o gerador mostra um código curto desse hash. No computador do dono, `--conferir` com `--codigo` confere se o pacote ainda é o mesmo. Não é assinatura digital.

## Versão v5: envio e privacidade

Se o comprador fornecer uma linha com `LAUDO_ENVIO_INICIO` e
`LAUDO_ENVIO_ARQUIVO`, o launcher envia o início antes de preparar a carga e o
pacote conferido ao fim. Envia também resultados reprovados ou inconclusivos.
Falha de envio não muda o veredito: o vendedor recebe a orientação de enviar
manualmente o pacote. Sem essas variáveis, nada é enviado.

As URLs são privadas e temporárias; não compartilhe a linha com terceiros.
O envio está embutido no launcher. Os programas de pedidos e recepção ficam
somente no servidor do comprador; não são necessários ao vendedor e não fazem
parte deste repositório.

O laudo mantém kernel e identidade da GPU, inclusive seu serial quando lido.
Não grava o nome do computador nem caminhos de procedência. As evidências
textuais removem usuário local, caminhos pessoais, IP e MAC. Os cabeçalhos do
pacote não levam dono/grupo locais nem horários dos arquivos. A conferência
continua usando os hashes dos conteúdos. Fotos e declarações escolhidas pela
pessoa precisam ser revisadas por ela antes de compartilhar.
