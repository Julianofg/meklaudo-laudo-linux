# Rodar o laudo da placa no Ubuntu

Isto é para um Ubuntu 24.04, com desktop X11/Wayland ou sem tela, e uma AMD no driver `amdgpu`. A carga leva **15 minutos**. Este repositório não inclui laudo de exemplo nem a pasta `exemplo/`.

## Laudo no computador do vendedor

Quem vende a placa roda o laudo no computador dele, sem fotos e sem os dados do dono. Não precisa clonar o projeto. O comando baixa o gerador do repositório público `Julianofg/meklaudo-laudo-linux` (só o laudo Linux), num commit fixo, e confere o SHA-256 de cada arquivo antes de rodar.

```sh
curl --connect-timeout 15 --max-time 120 -fsSL -o laudo-vendedor.sh \
  https://raw.githubusercontent.com/Julianofg/meklaudo-laudo-linux/2f6b7871f8afa411ee51abdc65ac39e31a26e1f3/laudo-vendedor.sh && \
echo '9944857bd35681d0ac927b37551b6a12079abee9bde32c245cbc85cce488585a  laudo-vendedor.sh' | sha256sum -c - && bash laudo-vendedor.sh
```

O SHA-256 desse arquivo é:

```text
9944857bd35681d0ac927b37551b6a12079abee9bde32c245cbc85cce488585a
```

Se houver mais de uma AMD, baixe o arquivo e rode `bash laudo-vendedor.sh --bdf 0000:05:00.0`.

A senha de administrador, se faltar programa ou grupo, aparece numa caixa (pkexec, ou sudo com zenity/kdialog) ou no terminal. O gerador não roda com sudo. O comando não aceita nem remove repositório do apt. Não há foto nem procedência: o que não foi declarado sai como «não informado».

No fim fica um único arquivo, `~/laudos-meklaudo/laudo-<data>-<bdf>.tar.gz`, com apenas as evidências listadas e conferidas. A conferência final olha esse arquivo, não a pasta de trabalho. Executáveis de trabalho ficam fora; os temporários são removidos ao sair. Se essa conferência falhar, o arquivo é renomeado para `laudo-<data>-<bdf>.NAO-CONFERIDO.tar.gz`, com o erro ao lado: não aceite e não é aprovação. Interrupções deixam aviso `interrompido.txt`, sem aprovação, e removem o pacote parcial. O código em letras grandes é o mesmo da seção 10. Anote-o fora desse computador e mande só o arquivo conferido.

O caminho com o repositório clonado continua sendo um comando na pasta deste arquivo:

```sh
bash laudo-gpu.sh
```

Ele detecta a placa antes de preparar programas, instala só o que falta, baixa o teste de memória, confere a máquina sem ligar a placa e grava `resultado-autoteste.txt`. Se falhar, mande esse arquivo. Se passar, ele mostra o próximo comando:

```sh
bash laudo-gpu.sh --laudo
```

Se houver mais de uma AMD, o script para e lista os BDFs. Escolha explicitamente nas duas etapas:

```sh
bash laudo-gpu.sh --bdf 0000:05:00.0
bash laudo-gpu.sh --bdf 0000:05:00.0 --laudo
```

O gerador também aceita `--bdf`. NVIDIA e Intel ainda não são suportadas. O nome vem literalmente do `lspci`, inclusive quando ele lista vários modelos; o laudo não escolhe um SKU. `laudo-rx6600.sh` continua como atalho e encaminha todos os argumentos.

Esse segundo comando refaz a conferência e, se passar, roda a carga de 15 minutos. A senha de administrador só aparece para instalar programa ou entrar nos grupos. O gerador não roda com sudo.

Rode o gerador como usuário normal. Ele recusa root. O gerador não usa sudo. Se o journal do kernel não for legível pelo usuário, o log fica inconclusivo. O resto deste arquivo é o detalhe, se precisar olhar por dentro.

## 1. Fotos e o que você declara

Pasta `~/fotos-rx6600`, com estes nomes se os arquivos existirem: `frente.jpg`, `verso.jpg`, `serial.jpg`, `caixa.jpg`, `nota.jpg`. Sem arquivo, o laudo diz que não foi anexado. Quem mede a placa pode seguir sem fotos. O dono anexa depois, no computador dele, como na seção 9.

`proveniencia.json` ao lado do script, ou `~/proveniencia.json` se você chamar o gerador na mão. O que ficar de fora ou `null` sai como «não informado». O script não cria esse arquivo e não preenche compra, preço, nota, caixa nem mineração. Se uma versão antiga criou o arquivo sozinha, apague antes de rodar — aqueles números não foram declarados por você.

```json
{
  "data_compra": null,
  "loja": null,
  "preco_pago_brl": null,
  "nota_fiscal_presente": true,
  "nota_fiscal_arquivo": null,
  "caixa_presente": true,
  "acessorios": null,
  "horas_uso_aprox": null,
  "mineracao": false,
  "observacao": null
}
```

Se a nota for um PDF de verdade (arquivo regular, não um link, e os bytes começam com `%PDF-`), ponha o caminho em `nota_fiscal_arquivo`. O script grava o SHA-256 desses bytes. Um arquivo de texto renomeado para `.pdf` é recusado.

A vitrine pública leva três respostas (nota presente, caixa, mineração), o firmware lido, só os quatro últimos caracteres do serial (`•••• 1A2B`) e as fotos de frente, verso e caixa, sem metadados. Serial completo, unique_id, foto do serial, nota, preço, loja, data, acessórios e horas ficam fora dela.

O serial completo fica no laudo HTML privado, no JSON e no manifest para comparar a placa em uma devolução. Alterar o serial depois invalida a conferência com o código anotado. São consultados `serial_number`, `unique_id`, os campos de serial de `board_info` e, se legível sem root, o Device Serial Number do `lspci`. O unique_id fica separado: não é tratado como serial da etiqueta. Sem serial exposto: «não informado pela placa — anote o serial da etiqueta».

## 2. Trazer o código

Instale `git` e `curl` antes de clonar. Este repositório contém só o laudo Linux.

```sh
sudo apt-get update
sudo apt-get install -y git curl ca-certificates
git clone https://github.com/Julianofg/meklaudo-laudo-linux.git
cd meklaudo-laudo-linux
```

## 3. Pacotes e o que o servidor sem monitor consegue rodar

O Ubuntu Server nem sempre tem o Universe ligado. Os pacotes precisam estar disponíveis antes: o script não altera repositórios do apt. `glmark2` no Noble é um pacote virtual. `glmark2 --off-screen` não é o caminho. Com o desktop ligado (Xorg ou Wayland), o gerador usa `vkmark --winsys xcb` ou `wayland`, ou `glmark2-x11` se estiver instalado. Esses não pedem DRM master. `glmark2-drm` e `vkmark --winsys kms` só entram quando não há servidor gráfico. O pacote `vkmark` do Noble não traz o plugin headless. As cenas do vkmark duram no máximo 15 s (menos em provas curtas) e usam saída por linha com `stdbuf`, para o registro avançar antes do corte. As do glmark2 duram 30 s.

```sh
sudo apt-get install -y software-properties-common
sudo apt-get update
sudo apt-get install -y python3 pciutils mesa-utils vulkan-tools vkmark libvulkan1 mesa-vulkan-drivers glmark2-drm
sudo usermod -aG render,video "$USER"
```

Entre de novo na sessão para os grupos valerem. Confira, ainda como usuário normal:

```sh
journalctl -k -b -n 5
ls -l /dev/dri
vkmark --help | grep -i headless || true
grep . /sys/class/drm/card*-*/status
```

`journalctl` tem de responder sem senha. Se falhar, o laudo fica inconclusivo; não há tentativa com sudo e log vazio não vira “zero incidente”. O `grep` do headless e o estado do conector são só conferência: não bloqueiam `glmark2-drm` nem `vkmark` com KMS.

O registro da placa aparece em uma linha, por exemplo «0 erros desde 01/01/2030 12:00 (exemplo fictício)». A data é a primeira entrada datada disponível do kernel neste boot, não a data da compra. Ao expandir, aparecem tipo, quantidade, primeira e última ocorrência. O JSON registra `total`, `inicio_registro` (ISO 8601) e `por_tipo` em `log_amdgpu`. Registro inacessível ou incompleto não inventa zero. Uma consulta por período sem novas entradas é válida quando o registro inicial do boot foi lido; um registro inicial vazio continua inconclusivo. Erros adicionais amdgpu são informativos; ring timeout e GPU reset continuam reprovando pelos mesmos critérios.

## 4. memtest_vulkan v0.5.0

Não instale o binário em `/usr/local/bin`. Baixe o tar.xz do release e deixe o script conferir o SHA-256 antes de extrair na pasta privada da saída.

```sh
cd ~
curl -L -o memtest_vulkan-v0.5.0_DesktopLinux_X86_64.tar.xz \
  https://github.com/GpuZelenograd/memtest_vulkan/releases/download/v0.5.0/memtest_vulkan-v0.5.0_DesktopLinux_X86_64.tar.xz
sha256sum memtest_vulkan-v0.5.0_DesktopLinux_X86_64.tar.xz
```

O digest esperado é:

```text
0e058c28b9d0d6eb04f5edeebce73e8106f88c4ea307d46e98c715da61117d52
```

O script extrai esse tar na pasta do laudo, recusa link, caminho absoluto e `..`, e chama o executável pelo caminho. O log precisa mostrar `v0.5.0`. No fim ele manda Ctrl+C (SIGINT) para o memtest imprimir o resumo e grava o código de saída.

## 5. Primeiro o autoteste, sem carregar a placa

Rode isto no servidor e mande o texto de volta. Cada linha diz PASSOU ou FALHOU. O programa sai com 0 só se todas passarem. Ele não liga `glmark2`, `vkmark` nem o memtest: só confere se dá para interromper um processo inofensivo, lê a temperatura pelo nome no sensor amdgpu, detecta a AMD pelo vendor `0x1002`, driver `amdgpu` e BDF, vê se as ferramentas 3D estão instaladas, confere o SHA-256 do tar e lê o diário do kernel.

```sh
cd ~/meklaudo-laudo-linux
python3 gerar_laudo_gpu.py \
  --autoteste-linux \
  --memtest-tar "$HOME/memtest_vulkan-v0.5.0_DesktopLinux_X86_64.tar.xz"
```

Só depois que esse comando sair com 0 é que a carga de 15 minutos pode rodar.

## 6. Comando da carga

A pré-checagem lista cada item que falta e sai com código 2 antes de abrir qualquer carga. Ela não imprime OK nesse caso. Exige uma única AMD cujo driver no sysfs seja `amdgpu`, junction finita e abaixo do teto de corte registrado (no máximo 105 °C), o tar conferido, e `glmark2-drm` ou `vkmark`. Antes da GPU, o script espera um processo inofensivo ficar pronto (no Linux, pai e filho no mesmo grupo), manda SIGTERM e, se precisar, SIGKILL, e só continua se o grupo tiver saído de verdade. Se essa autoverificação falha, a carga não começa e o programa sai com código 2.

Com o desktop ligado a ordem é `vkmark --winsys xcb` (ou wayland) e, se existir, `glmark2-x11`. Sem servidor gráfico a ordem é o plugin headless, se estiver instalado, depois `glmark2-drm` e `vkmark --winsys kms`. As cenas do vkmark duram no máximo 15 s (menos em provas curtas), e as do glmark2 duram 30 s; repetem-se para cobrir a janela. O memtest só começa depois que o renderizador confirma a AMD selecionada. Se a carga 3D cai, ele é interrompido e um PASS de janela curta não aprova a VRAM. O código 72, sozinho, é a saída limpa do Ctrl+C dessa ferramenta (assinatura 64 mais o handler gracioso). A ferramenta 3D tem de seguir viva e o registro precisa avançar de novo em cada janela de 60 s, ao longo de pelo menos 90% do tempo, com código de saída conferido. Um único avanço no log não valida a carga. Se ela parar de progredir, o veredito fica inconclusivo. Se ela ficar viva sem nenhum avanço, ou se o kernel registrar GPU reset / ring timeout da amdgpu, fica reprovado. O tempo em que só o teste de memória continua não conta como janela 3D.

Além do progresso, a avaliação térmica exige ocupação da GPU ≥90% e potência ≥90% do teto congelado no início da medição em ≥90% das amostras. É um critério conservador deste laudo, não uma especificação do fabricante. Carga leve ou medição ausente deixa as temperaturas inconclusivas, mesmo que estejam baixas. Ocupação, potência, teto, temperaturas, ventoinha e clock ficam no CSV. Ventoinha parada, sozinha, não comprova defeito nem carga suficiente.

A saída padrão é uma pasta nova em `~/laudos-meklaudo/<data-hora>/`, com permissão 0700. Não use uma pasta que já existe.

```sh
cd ~/meklaudo-laudo-linux
python3 gerar_laudo_gpu.py \
  --duracao-min 15 \
  --memtest-tar "$HOME/memtest_vulkan-v0.5.0_DesktopLinux_X86_64.tar.xz" \
  --fotos "$HOME/fotos-rx6600"
```

Acrescente `--proveniencia "$HOME/proveniencia.json"` só quando esse arquivo existir e você tiver escrito o que ele diz. Sem o arquivo, a procedência fica «não informado».

`--sem-estresse` só lê o que der e o veredito fica inconclusivo. A prévia histórica não é distribuída neste repositório.

## 7. Onde sai o laudo

| Arquivo | Uso |
| --- | --- |
| `laudo.html` | laudo completo |
| `laudo.json` | números, inclusive o que a vitrine não mostra |
| `telemetria.csv` | uma linha por segundo |
| `manifest.json` | SHA-256 de cada arquivo |
| `publico/laudo-vitrine.html` | página pública |
| `publico/fotos/` | frente, verso e caixa, sem metadados de câmera |
| `publico/manifest.json` | hashes só desse pacote |
| `estresse-3d.log` / `estresse-vram.log` | o que as ferramentas imprimiram |

O card de 1080×1350 está no final do HTML.

## 8. Como ler o veredito

- **aprovado** — pelo menos 900 s pedidos e 810 s efetivos (também ≥90% da duração pedida), placa confirmada, ferramenta 3D viva e avançando em cada janela de 60 s por pelo menos 90% do tempo, sensores cobrindo 90%, delta até 18 °C, junction até o teto registrado (no máximo 92 °C), VRAM sem erros nessa placa, log do kernel sem ring timeout nem GPU reset
- **atenção** — delta de 19 a 25 °C, ou junction acima do teto de aprovação e abaixo do teto de corte registrados, com o resto aprovado
- **reprovado** — delta acima de 25 °C, junction no teto de corte registrado (no máximo 105 °C), erro de VRAM na placa certa, ring timeout ou GPU reset, travamento sem avanço, ou o corte de segurança
- **inconclusivo** — faltou medição, a janela ficou curta, o desenho parou de progredir, o teste caiu em llvmpipe, ou o log do kernel não foi lido por inteiro. Não é aprovação

Os limites são registrados em `stress.limites` no JSON e com a origem no HTML:

- Potência: registra `power1_cap`, `power1_cap_default` e `power1_cap_max` do hwmon, em watts, e o estado do teto. O critério congela o cap inicial. Teto reduzido, modificado durante a carga ou sem referência padrão confiável não aprova a térmica; o máximo não substitui o padrão ausente.
- Junction: lê `temp2_crit` e `temp2_emergency` quando existem e usa o menor. A aprovação mantém no máximo 92 °C e o corte no máximo 105 °C; um limite menor do hardware torna ambos mais rigorosos. Sem esses arquivos, mantém 92/105 °C e registra o fallback conservador. Isso preserva os critérios da RX 6600.
- Delta: até 18 °C; ocupação ≥90%, potência ≥90% do teto em ≥90% das amostras, cobertura e janela ≥90%, VRAM PASSed sem erros e kernel sem timeout/reset continuam exigidos.

O nome Vulkan só confirma a placa se for único e `vulkaninfo`, consultado no mesmo ambiente da carga com seleção por BDF, o ligar a vendor, device e BDF completos. Nomes duplicados exigem identidade física explícita no registro; sem ela, o laudo é inconclusivo. A consulta fica em `identidade-vulkan.txt`. llvmpipe continua inconclusivo. O memtest precisa imprimir o device id e bus/device corretos; como a versão atual não informa domínio/função, BDF com domínio ou função diferente de zero fica inconclusivo, sem identidade inventada.

Um sensor que não existe aparece como **não disponível**. Não trate isso como zero. As horas projetadas do computador não entram no veredito: não são um contador da placa.

## 9. Fotos no computador do dono

O vendedor roda o laudo no computador dele, sem fotos. A pasta gerada vai para o dono. As fotos não entram no computador do vendedor.

No computador do dono, sem a placa e sem repetir a medição:

```sh
python3 gerar_laudo_gpu.py \
  --anexar-fotos ~/laudos-meklaudo/PASTA-DO-VENDEDOR \
  --fotos ~/fotos-rx6600 \
  --codigo XXXX-XXXX-XXXX \
  --saida ~/laudos-meklaudo/PASTA-NOVA-COM-FOTOS
```

`--anexar-fotos` também aceita o `tar.gz` que o vendedor envia, no lugar da pasta. `--codigo` é o código anotado na hora da medição. Se ele não bater, o comando para e não cria a pasta nova. Sem `--codigo`, o comando recusa a anexação. `conferencia.txt` corrompido e arquivos extras também são recusados.

O comando lê `manifest.json` da pasta do vendedor e confere o SHA-256 de cada arquivo listado. Se algum não bater, ele para e não cria a pasta nova. A pasta do vendedor não é alterada.

A pasta nova repete a identificação, a data da medição, os números e o veredito. Ela traz o HTML privado e a vitrine pública com as fotos. Na vitrine entram só frente, verso e caixa, sem metadados de câmera. O manifest novo registra a data em que as fotos foram anexadas e o SHA-256 do manifest original.

`--saida` precisa ser uma pasta que ainda não existe e que não fique dentro da pasta original. Sem `--saida`, a pasta nova cai em `~/laudos-meklaudo/<data-hora>-fotos`.

## 10. Código de conferência

No fim da medição o gerador mostra um código em letras grandes, no formato `XXXX-XXXX-XXXX`. O comando do vendedor mostra o mesmo código outra vez, depois de dizer onde está o arquivo. São os 12 primeiros caracteres hexadecimais do SHA-256 de `manifest.json`, em três grupos. O SHA-256 completo fica em `conferencia.txt`, dentro do pacote, fora da lista do manifest (esse arquivo guarda o hash do próprio manifest).

Quem mede anota o código fora daquele computador, num papel ou no telefone, antes de entregar o arquivo. No computador do dono:

```sh
python3 gerar_laudo_gpu.py \
  --conferir ~/laudos-meklaudo/laudo-DATA-BDF.tar.gz \
  --codigo XXXX-XXXX-XXXX
```

No lugar do `tar.gz` pode ir a pasta descompactada. O comando confere o SHA-256 de cada arquivo listado no manifest e se o código é o daquele manifest. Se `conferencia.txt` estiver presente, o SHA-256 gravado nele também tem de ser o do manifest.

Isso mostra que o pacote não mudou depois que o código foi anotado. Não é assinatura digital: não diz quem rodou a medição, e quem teve o arquivo nas mãos pode montar outro pacote, com outro código.

Aprovação exige uma prova de pelo menos 15 minutos pedidos. Provas curtas são inconclusivas também no card e na vitrine. Cada rodada 3D registra o código e a causa da saída; só conclusão normal com Score permite relançamento. Sinal externo ou saída inesperada impede aprovação.

O código prova que o pacote não mudou depois de anotado, mas não prova que o vendedor não manipulou dados ou medições antes da anotação. Contra vendedor desonesto, só medição supervisionada. Um código entregue pelo próprio vendedor não autentica a medição.

Fotos podem mostrar serial, etiqueta ou dados pessoais nos pixels, mesmo sem metadados. O dono deve olhar cada imagem antes de publicar.

## Manutenção da publicação (para o mantenedor)

Depois de publicar um commit com os módulos, rode `bash preparar-publicacao.sh <commit-do-gerador>`. Publique o script com os hashes atualizados e fixe a URL de entrada no commit que contém esse script. Confira o download sem login antes de divulgar.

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
