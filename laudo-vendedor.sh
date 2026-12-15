#!/usr/bin/env bash
# Laudo no computador do vendedor, sem fotos e sem dados do dono.
# Repositório público só deste laudo (não é o projeto inteiro).
# Use a linha com conferência automática publicada no guia RODAR-NO-UBUNTU.md.
# A senha de administrador só instala programas ou configura grupos.
# O gerador roda como usuário comum.
set -euo pipefail

# Versão imutável do gerador, conferida antes de importar.
REF_GERADOR="0c215fdc020ae1f47ceb5a4a4672ae908d17a89a"
HASH_GERAR="09ba796ce75910cd8747824353d98a2693fe4cbe1e69b7ebdaa233356a28b412"
HASH_SEGURANCA="aec1cfd0bfbb034bb52d82897c7a95a114a3ec922060fec13ba0335c84d52f1f"
BASE="${LAUDO_VENDEDOR_BASE:-https://raw.githubusercontent.com/Julianofg/meklaudo-laudo-linux/${REF_GERADOR}}"

TAR_NOME="memtest_vulkan-v0.5.0_DesktopLinux_X86_64.tar.xz"
TAR_SHA="0e058c28b9d0d6eb04f5edeebce73e8106f88c4ea307d46e98c715da61117d52"
TAR_URL="https://github.com/GpuZelenograd/memtest_vulkan/releases/download/v0.5.0/${TAR_NOME}"

if [ -t 1 ]; then
  VERDE=$'\033[32m'
  VERMELHO=$'\033[31m'
  AMARELO=$'\033[33m'
  AZUL=$'\033[36m'
  RESET=$'\033[0m'
else
  VERDE=""
  VERMELHO=""
  AMARELO=""
  AZUL=""
  RESET=""
fi

info() { printf '%s\n' "${AZUL}$*${RESET}"; }
ok() { printf '%s\n' "${VERDE}$*${RESET}"; }
aviso() { printf '%s\n' "${AMARELO}$*${RESET}"; }
erro() { printf '%s\n' "${VERMELHO}Erro: $*${RESET}" >&2; exit 1; }

uso() {
  printf '%s\n' "Uso: bash laudo-vendedor.sh [--bdf 0000:05:00.0]"
  printf '%s\n' "Pelo repositório público, sem clonar:"
  printf '%s\n' "  Use a linha com SHA-256 em RODAR-NO-UBUNTU.md."
}

if [ "${1:-}" = "-h" ] || [ "${1:-}" = "--help" ]; then
  uso
  exit 0
fi

if [ "$(id -u)" -eq 0 ]; then
  erro "Rode como usuário comum, sem sudo. O gerador recusa administrador."
fi

BDF_FLAG=()
while [ "$#" -gt 0 ]; do
  case "$1" in
    --bdf)
      [ "$#" -ge 2 ] || erro "Falta o BDF depois de --bdf."
      BDF_FLAG=(--bdf "$2")
      shift 2
      ;;
    *) erro "Uso: bash laudo-vendedor.sh [--bdf 0000:05:00.0]" ;;
  esac
done

TMP="$(mktemp -d /tmp/laudo-vendedor.XXXXXX)"
chmod 700 "$TMP"
if [ -n "${LAUDO_VENDEDOR_MARCA:-}" ]; then
  printf '%s\n' "$TMP" > "$LAUDO_VENDEDOR_MARCA"
fi
PARCIAL=""
FILHO=""
DESTINO="${LAUDO_VENDEDOR_DESTINO:-$HOME/laudos-meklaudo}"
limpar() {
  local codigo=$?
  if [ -n "$PARCIAL" ]; then rm -f -- "$PARCIAL"; fi
  if [ -n "${TMP:-}" ] && [ -d "$TMP" ]; then
    rm -rf -- "$TMP"
  fi
  exit "$codigo"
}
trap limpar EXIT
interromper() {
  trap '' INT TERM
  if [ -n "$FILHO" ]; then
    kill -TERM "$FILHO" 2>/dev/null || true
    wait "$FILHO" 2>/dev/null || true
  fi
  mkdir -p -- "$DESTINO"
  chmod 700 "$DESTINO"
  printf '%s\n' "Interrompido: medição ou pacote incompleto. Não é aprovação." > "$DESTINO/interrompido.txt"
  aviso "Interrompido. Não há aprovação; o arquivo parcial será removido."
  exit "$1"
}
trap 'interromper 130' INT
trap 'interromper 143' TERM
executar_interrompivel() {
  "$@" <&0 &
  FILHO=$!
  local codigo=0
  wait "$FILHO" || codigo=$?
  FILHO=""
  return "$codigo"
}

# Embutido de recebedor/enviar.sh: nenhum download extra sem hash.
# HTTP só em loopback e com opt-in explícito dos testes offline.
enviar() {
  local protocolo='=https' codigo
  if [[ $# != 2 || ! -f $2 ]]; then return 2; fi
  case "$1" in
    https://*) ;;
    http://127.0.0.1:*)
      [[ "${LAUDO_ENVIO_TESTE_LOCAL:-}" = 1 && "$1" =~ ^http://127\.0\.0\.1:[0-9]+/ ]] || return 2
      protocolo='=http'
      ;;
    *) return 2 ;;
  esac
  codigo="$(curl --fail --silent --show-error --connect-timeout 15 --max-time "${ENVIO_MAX_TIME:-1800}" \
    --retry 3 --retry-delay 2 --retry-max-time "${ENVIO_RETRY_MAX:-7200}" --retry-all-errors \
    --proto "$protocolo" --output /dev/null --write-out '%{http_code}' \
    --upload-file "$2" "$1" 2>/dev/null)" || return 1
  [[ "$codigo" == 2?? ]]
}

enviar_inicio() {
  local ENVIO_MAX_TIME=30 ENVIO_RETRY_MAX=120
  [ -n "${LAUDO_ENVIO_INICIO:-}" ] || return 0
  if env -u PYTHONHOME -u PYTHONPATH -u LD_LIBRARY_PATH python3 - "$TMP" "$DESTINO" "$REF_GERADOR" "${BDF_FLAG[@]}" <<'PYINICIO'
import datetime as dt
import fcntl
import json
import os
import sys
sys.path.insert(0, sys.argv[1])
import gerar_laudo_gpu as g
try:
    card = g.find_amdgpu_card(sys.argv[5] if len(sys.argv) > 5 else None)
    ident = g.read_identity(card["card_path"], card["dev_path"])
    os.makedirs(sys.argv[2], mode=0o700, exist_ok=True)
    # Um contador persistente por destino; não contém URL nem dados do computador.
    fd = os.open(os.path.join(sys.argv[2], ".tentativas-envio"),
                 os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+") as counter:
        fcntl.flock(counter, fcntl.LOCK_EX)
        tentativa = int(counter.read() or "0") + 1
        counter.seek(0)
        counter.write(str(tentativa))
        counter.truncate()
    inicio = {"horario": dt.datetime.now(dt.timezone.utc).isoformat(),
              "modelo": ident.get("model"), "bdf": ident.get("pci_bdf"),
              "vbios": ident.get("vbios_version"), "gerador_commit": sys.argv[3],
              "tentativa": tentativa}
    if ident.get("serial"):
        inicio["serial"] = ident["serial"]
    with open(os.path.join(sys.argv[1], "inicio.json"), "w", encoding="utf-8") as output:
        json.dump(inicio, output, ensure_ascii=False)
except Exception:
    # Nenhuma exceção deve imprimir dados locais ou a URL assinada.
    sys.exit(1)
PYINICIO
  then
    if executar_interrompivel enviar "$LAUDO_ENVIO_INICIO" "$TMP/inicio.json"; then
      ok "Início enviado ao comprador."
      return 0
    fi
  fi
  aviso "Não consegui enviar o início ao comprador. Vou continuar o laudo."
  return 0
}

enviar_pacote() {
  [ -n "${LAUDO_ENVIO_ARQUIVO:-}" ] || return 0
  if executar_interrompivel enviar "$LAUDO_ENVIO_ARQUIVO" "$1"; then
    ok "Laudo enviado ao comprador"
  else
    aviso "Não consegui enviar o laudo. Envie manualmente ao comprador o arquivo: $1"
  fi
  return 0
}

ARQUIVO_PACOTE=""
conferir_entregue() {
  local arq="$1"
  local relato recusado motivo
  relato="$(mktemp)"
  if env -u PYTHONHOME -u PYTHONPATH -u LD_LIBRARY_PATH python3 - "$TMP" "$(dirname "${BASH_SOURCE[0]}")" "$arq" >"$relato" 2>&1 <<'PY'
import os
import sys
sys.path[:0] = sys.argv[1:3]
import gerar_laudo_gpu as g
arquivo = sys.argv[3]
aberto = g.abrir_pacote(arquivo)
try:
    digest, _bruto = g.seg.sha256_arquivo(os.path.join(aberto.raiz, "manifest.json"))
    codigo = g.codigo_de_digest(digest)
    g.exigir_codigo(aberto.raiz, codigo)
    g.mostrar_codigo(digest, codigo)
finally:
    aberto.fechar()
PY
  then
    cat "$relato"
    rm -f -- "$relato"
    return 0
  fi
  recusado="$(dirname "$arq")/$(basename "$arq" .tar.gz).NAO-CONFERIDO.tar.gz"
  if [ -e "$recusado" ]; then
    rm -f -- "$relato"
    erro "Não consegui preservar o pacote: já existe $recusado"
  fi
  mv -- "$arq" "$recusado"
  chmod 600 "$recusado"
  motivo="${recusado}.motivo.txt"
  {
    printf '%s\n' "NAO CONFERIDO. Não aceite este pacote. Não é aprovação."
    printf '%s\n' "A conferência final falhou. A medição foi preservada neste arquivo para não se perder."
    cat "$relato"
  } > "$motivo"
  chmod 600 "$motivo"
  rm -f -- "$relato"
  ARQUIVO_PACOTE=""
  aviso "Não aceite este pacote. Não é aprovação."
  aviso "A medição foi preservada. Não entregue este arquivo: $recusado"
  aviso "O erro está em: $motivo"
  erro "O pacote não conferiu com o próprio código. Ele ficou como NAO-CONFERIDO."
}
empacotar() {
  local pasta="$1" destino="$2" bdf="$3"
  local data nome arq etapa codigo_txt
  mkdir -p -- "$destino"
  chmod 700 "$destino"
  data="$(date +%Y%m%d-%H%M%S)"
  nome="laudo-${data}-$(printf '%s' "$bdf" | tr ':' '-')"
  arq="${destino}/${nome}.tar.gz"
  if [ -e "$arq" ]; then
    erro "Já existe $arq. Espere um segundo e rode de novo."
  fi
  DESTINO="$destino"
  PARCIAL="${arq}.parcial"
  if ! executar_interrompivel env -u PYTHONHOME -u PYTHONPATH -u LD_LIBRARY_PATH python3 - "$TMP" "$(dirname "${BASH_SOURCE[0]}")" "$pasta" "${arq}.parcial" "$nome" <<'PYPACOTE'
import sys
sys.path[:0] = sys.argv[1:3]
import gerar_laudo_gpu as g
g.empacotar_laudo(*sys.argv[3:])
PYPACOTE
  then
    rm -f -- "${arq}.parcial"
    erro "Não consegui montar e conferir o pacote do laudo."
  fi
  mv -- "${arq}.parcial" "$arq"
  PARCIAL=""
  chmod 600 "$arq"
  ARQUIVO_PACOTE="$arq"
  conferir_entregue "$arq"
  enviar_pacote "$arq"
  codigo_txt="$(awk -F= '/^codigo=/{print $2; exit}' "$pasta/conferencia.txt" 2>/dev/null || true)"
  printf '%s\n' "O arquivo para enviar ao dono está em:"
  printf '%s\n' "$arq"
  if [ -n "$codigo_txt" ]; then
    printf '%s\n' "Código de conferência: $codigo_txt"
  fi
}

if [ "${LAUDO_VENDEDOR_SO_EMPACOTAR:-}" = "1" ]; then
  [ -n "${LAUDO_VENDEDOR_PASTA:-}" ] || erro "Falta a pasta do laudo para empacotar."
  [ -d "$LAUDO_VENDEDOR_PASTA" ] || erro "A pasta do laudo não existe."
  [ -n "${LAUDO_VENDEDOR_DESTINO:-}" ] || erro "Falta a pasta de destino do pacote."
  empacotar "$LAUDO_VENDEDOR_PASTA" "$LAUDO_VENDEDOR_DESTINO" "${LAUDO_VENDEDOR_BDF:-sem-bdf}"
  exit 0
fi

if ! command -v sha256sum >/dev/null 2>&1; then
  erro "Falta o comando sha256sum para conferir os arquivos."
fi

if [ ! -d "$BASE" ] && ! command -v curl >/dev/null 2>&1; then
  erro "Falta curl. Instale antes: sudo apt-get install -y curl ca-certificates"
fi

baixar_um() {
  local nome="$1" destino="$2"
  if [ -d "$BASE" ]; then
    [ -f "$BASE/$nome" ] || erro "Não achei $nome em $BASE."
    cp -- "$BASE/$nome" "$destino"
    return 0
  fi
  case "$BASE" in
    http://*|https://*)
      if ! executar_interrompivel curl --connect-timeout 15 --max-time 120 -fsSL --retry 3 --retry-delay 2 -o "${destino}.parcial" "${BASE%/}/$nome"; then
        rm -f -- "${destino}.parcial"
        erro "Não consegui baixar $nome."
      fi
      mv -- "${destino}.parcial" "$destino"
      ;;
    *)
      erro "A origem dos arquivos não existe: $BASE"
      ;;
  esac
}

conferir_baixado() {
  local nome esperado destino real
  case "$BASE" in
    https://raw.githubusercontent.com/Julianofg/meklaudo-laudo-linux/0000000000000000000000000000000000000000*)
      erro "O commit público do gerador ainda não foi gravado. Veja preparar-publicacao.sh."
      ;;
  esac
  for nome in gerar_laudo_gpu.py laudo_seguranca.py; do
    case "$nome" in
      gerar_laudo_gpu.py) esperado="$HASH_GERAR" ;;
      laudo_seguranca.py) esperado="$HASH_SEGURANCA" ;;
      *) erro "Arquivo interno desconhecido." ;;
    esac
    destino="$TMP/$nome"
    baixar_um "$nome" "$destino"
    real="$(sha256sum "$destino" | awk '{print $1}')"
    if [ "$real" != "$esperado" ]; then
      rm -f -- "$destino"
      erro "O arquivo $nome não confere com o SHA-256 esperado. Parei para não rodar um gerador trocado."
    fi
  done
  ok "Os arquivos do gerador conferem com o commit $REF_GERADOR."
}

conferir_baixado

if [ "${LAUDO_VENDEDOR_SO_CONFERIR:-}" = "1" ]; then
  exit 0
fi

enviar_inicio

if [ "${LAUDO_VENDEDOR_SEM_CARGA:-}" = "1" ]; then
  aviso "Teste de envio sem carga. O laudo será inconclusivo."
  SAIDA="$TMP/laudo-saida"
  executar_interrompivel env -u PYTHONHOME -u PYTHONPATH -u LD_LIBRARY_PATH python3 \
    "$TMP/gerar_laudo_gpu.py" "${BDF_FLAG[@]}" --sem-estresse --saida "$SAIDA"
  if ! env -u PYTHONHOME -u PYTHONPATH -u LD_LIBRARY_PATH python3 - "$SAIDA/laudo.json" <<'PYTESTE'
import json
import sys
with open(sys.argv[1], encoding="utf-8") as arquivo:
    sys.exit(json.load(arquivo)["veredito"]["geral"] != "inconclusivo")
PYTESTE
  then
    erro "Teste sem carga exige veredito inconclusivo. Pacote não enviado."
  fi
  empacotar "$SAIDA" "$DESTINO" "sem-carga"
  exit 0
fi

if ! command -v apt-get >/dev/null 2>&1; then
  erro "Este comando é para o Ubuntu. Não achei o instalador apt."
fi

tem_tela() {
  [ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]
}

SUDO_EXPLICADO=0
explicar_sudo() {
  if [ "$SUDO_EXPLICADO" -eq 0 ]; then
    aviso "Vou pedir a senha de administrador. Ela serve só para instalar o que falta ou para te colocar nos grupos da placa. O teste e o laudo não usam administrador."
    SUDO_EXPLICADO=1
  fi
}

# pkexec quando há tela; senão sudo -A com a caixa do zenity ou do kdialog; senão o terminal.
como_admin() {
  local ask
  if tem_tela && command -v pkexec >/dev/null 2>&1; then
    pkexec "$@"
    return
  fi
  if tem_tela && command -v sudo >/dev/null 2>&1; then
    ask="$TMP/askpass.sh"
    if command -v zenity >/dev/null 2>&1; then
      printf '%s\n' '#!/bin/sh' 'exec zenity --password --title="Laudo da placa" --text="Senha de administrador. Ela só instala programa ou coloca você nos grupos da placa."' > "$ask"
      chmod 700 "$ask"
      SUDO_ASKPASS="$ask" sudo -A "$@"
      return
    fi
    if command -v kdialog >/dev/null 2>&1; then
      printf '%s\n' '#!/bin/sh' 'exec kdialog --password "Senha de administrador. Ela só instala programa ou coloca você nos grupos da placa."' > "$ask"
      chmod 700 "$ask"
      SUDO_ASKPASS="$ask" sudo -A "$@"
      return
    fi
  fi
  if [ -t 0 ] || [ -t 1 ]; then
    sudo "$@"
    return
  fi
  erro "Não há caixa de senha nem terminal para pedir a senha. Baixe o script e rode: bash laudo-vendedor.sh"
}

universo_ligado() {
  local arq
  local arquivos=()
  shopt -s nullglob
  arquivos=(/etc/apt/sources.list /etc/apt/sources.list.d/*.list /etc/apt/sources.list.d/*.sources)
  shopt -u nullglob
  for arq in "${arquivos[@]}"; do
    if [ -f "$arq" ] && grep -Eq '^[^#]*universe' "$arq"; then
      return 0
    fi
  done
  return 1
}

pacote_instalado() {
  dpkg-query -W -f='${Status}' "$1" 2>/dev/null | grep -q 'ok installed'
}

sem_senha() {
  erro "O sudo não pediu a senha, então este comando não chegou a rodar: $*. Abra um terminal e rode esse comando."
}

atualizar_listas() {
  local codigo=0
  set +e
  como_admin apt-get update
  codigo=$?
  set -e
  if [ "$codigo" -eq 0 ]; then
    return 0
  fi
  if [ "$codigo" -eq 1 ]; then
    sem_senha "sudo apt-get update"
  fi
  aviso "A lista de programas não atualizou por inteiro. Veja acima a linha que começa com E:."
  aviso "Costuma ser um repositório de terceiros, não o do Ubuntu. Sigo com o que atualizou."
  aviso "Este comando não aceita nem remove repositório."
  REPO_COM_ERRO=1
}

instalar() {
  local codigo=0
  set +e
  como_admin env DEBIAN_FRONTEND=noninteractive apt-get install -y "$@"
  codigo=$?
  set -e
  if [ "$codigo" -eq 0 ]; then
    return 0
  fi
  if [ "$codigo" -eq 1 ]; then
    sem_senha "sudo apt-get install -y $*"
  fi
  if [ "${REPO_COM_ERRO:-0}" -eq 1 ]; then
    erro "Não consegui instalar: $*. Arrume ou desligue o repositório da linha E: acima e rode de novo. Este comando não mexe na lista."
  fi
  erro "Não consegui instalar: $*."
}

info "1. Programas"
if ! universo_ligado; then
  erro "O Universe não está habilitado. Configure os pacotes necessários antes de rodar. Este comando não altera repositórios."
fi

FALTAM=()
for pkg in python3 pciutils glmark2-drm vkmark mesa-vulkan-drivers vulkan-tools curl ca-certificates; do
  if ! pacote_instalado "$pkg"; then
    FALTAM+=("$pkg")
  fi
done

if [ "${#FALTAM[@]}" -gt 0 ]; then
  explicar_sudo
  info "Faltam: ${FALTAM[*]}. Vou instalar só esses."
  atualizar_listas
  instalar "${FALTAM[@]}"
  ok "Programas instalados."
else
  ok "Os programas já estão instalados."
fi

info "2. Grupos da placa (render e video)"
GRUPOS="$(id -nG)"
FALTA_GRUPO=0
for g in render video; do
  if ! printf '%s\n' "$GRUPOS" | tr ' ' '\n' | grep -qx "$g"; then
    FALTA_GRUPO=1
  fi
done
if [ "$FALTA_GRUPO" -eq 1 ]; then
  explicar_sudo
  info "Você ainda não está nos grupos render e video. Vou te incluir."
  como_admin usermod -aG render,video "$(id -un)"
  aviso "Pronto. Saia da sessão, entre de novo e rode o mesmo comando outra vez."
  aviso "Sem isso o sistema não deixa ler a placa."
  exit 1
fi
ok "Você já está nos grupos render e video."

info "3. Placa"
if [ "${#BDF_FLAG[@]}" -gt 0 ]; then
  BDF="$(env -u PYTHONHOME -u PYTHONPATH -u LD_LIBRARY_PATH python3 - "$TMP" "${BDF_FLAG[@]}" <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
import gerar_laudo_gpu as g
try:
    card = g.find_amdgpu_card(sys.argv[3] if len(sys.argv) > 3 else None)
except RuntimeError as exc:
    print(str(exc), file=sys.stderr)
    sys.exit(2)
print(card["pci_bdf"])
PY
)"
else
  BDF="$(env -u PYTHONHOME -u PYTHONPATH -u LD_LIBRARY_PATH python3 - "$TMP" <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
import gerar_laudo_gpu as g
try:
    card = g.find_amdgpu_card(None)
except RuntimeError as exc:
    print(str(exc), file=sys.stderr)
    sys.exit(2)
print(card["pci_bdf"])
PY
)"
fi
ok "Placa: $BDF"

info "4. Arquivo do teste de memória"
if ! command -v curl >/dev/null 2>&1; then
  erro "O curl não ficou disponível."
fi
if ! executar_interrompivel curl --connect-timeout 15 --max-time 300 -fL --retry 3 --retry-delay 2 -o "$TMP/${TAR_NOME}.parcial" "$TAR_URL"; then
  rm -f -- "$TMP/${TAR_NOME}.parcial"
  erro "Não consegui baixar o teste de memória."
fi
mv -- "$TMP/${TAR_NOME}.parcial" "$TMP/$TAR_NOME"
REAL="$(sha256sum "$TMP/$TAR_NOME" | awk '{print $1}')"
if [ "$REAL" != "$TAR_SHA" ]; then
  rm -f -- "$TMP/$TAR_NOME"
  erro "O arquivo do teste de memória não confere. Parei para não usar um arquivo errado."
fi
ok "O arquivo do teste de memória confere."

DESTINO="${LAUDO_VENDEDOR_DESTINO:-$HOME/laudos-meklaudo}"

info "5. Conferência da máquina, sem ligar a placa"
set +e
env -u PYTHONHOME -u PYTHONPATH -u LD_LIBRARY_PATH python3 "$TMP/gerar_laudo_gpu.py" "${BDF_FLAG[@]}" \
  --autoteste-linux \
  --memtest-tar "$TMP/$TAR_NOME" \
  | tee "$TMP/resultado-autoteste.txt"
CODIGO="${PIPESTATUS[0]}"
set -e
if [ "$CODIGO" -ne 0 ]; then
  mkdir -p -- "$DESTINO"
  chmod 700 "$DESTINO"
  cp -- "$TMP/resultado-autoteste.txt" "$DESTINO/resultado-autoteste.txt"
  aviso "O autoteste não passou. O texto está em: $DESTINO/resultado-autoteste.txt"
  exit "$CODIGO"
fi
ok "Autoteste OK. Vou rodar a carga de 15 minutos, sem fotos e sem procedência."

info "6. Laudo completo (15 minutos). Não desligue o computador."
SAIDA="$TMP/laudo-saida"
set +e
executar_interrompivel env -u PYTHONHOME -u PYTHONPATH -u LD_LIBRARY_PATH python3 "$TMP/gerar_laudo_gpu.py" "${BDF_FLAG[@]}" \
  --duracao-min 15 \
  --memtest-tar "$TMP/$TAR_NOME" \
  --saida "$SAIDA"
CODIGO=$?
set -e
if [ ! -f "$SAIDA/manifest.json" ]; then
  erro "O laudo não concluiu e não há pacote para enviar."
fi

info "7. Pacote único"
empacotar "$SAIDA" "$DESTINO" "$BDF"

aviso "Anote o código fora deste computador, antes de entregar o arquivo."
aviso "Isto mostra que o pacote não mudou depois da anotação. Não é assinatura digital."
ok "O pacote contém só evidências conferidas, sem executáveis. Os programas temporários são removidos ao sair."
if [ "$CODIGO" -ne 0 ]; then
  aviso "O laudo não concluiu. O pacote parcial está no caminho acima."
  exit "$CODIGO"
fi
exit 0
