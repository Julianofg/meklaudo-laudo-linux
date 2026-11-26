#!/usr/bin/env bash
# Um comando para preparar o Ubuntu e outro para o laudo de 15 minutos.
# Rode como usuário comum. A senha de administrador só instala pacote ou grupo.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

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

SUDO_EXPLICADO=0
explicar_sudo() {
  if [ "$SUDO_EXPLICADO" -eq 0 ]; then
    aviso "Vou pedir a senha de administrador. Ela serve só para instalar o que falta ou para te colocar nos grupos da placa. O teste e o laudo não usam administrador."
    SUDO_EXPLICADO=1
  fi
}

if [ "$(id -u)" -eq 0 ]; then
  erro "Rode como usuário comum, sem sudo: bash laudo-gpu.sh"
fi

MODO="preparar"
BDF_FLAG=()
while [ "$#" -gt 0 ]; do
  case "$1" in
    --laudo) MODO="laudo"; shift ;;
    --bdf)
      [ "$#" -ge 2 ] || erro "Falta o BDF depois de --bdf."
      BDF_FLAG=(--bdf "$2"); shift 2 ;;
    *) erro "Uso: bash laudo-gpu.sh [--bdf 0000:05:00.0] [--laudo]" ;;
  esac
done

TAR_NOME="memtest_vulkan-v0.5.0_DesktopLinux_X86_64.tar.xz"
TAR_SHA="0e058c28b9d0d6eb04f5edeebce73e8106f88c4ea307d46e98c715da61117d52"
TAR_URL="https://github.com/GpuZelenograd/memtest_vulkan/releases/download/v0.5.0/${TAR_NOME}"
TAR_PATH="${ROOT}/${TAR_NOME}"

if ! command -v apt-get >/dev/null 2>&1; then
  erro "Este comando é para o Ubuntu. Não achei o instalador apt."
fi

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

# sudo devolve 1 quando ele mesmo não roda o comando (sem senha, sem terminal).
# apt-get devolve 100 quando o comando rodou e falhou. Os dois não são a mesma coisa.
rodar_sudo() {
  if [ "${LAUDO_TESTE_SUDO:-}" = "1" ]; then
    return "${LAUDO_TESTE_CODIGO:?}"
  fi
  local codigo=0
  set +e
  sudo "$@"
  codigo=$?
  set -e
  return "$codigo"
}

sem_senha() {
  erro "O sudo não pediu a senha, então este comando não chegou a rodar: $*. Abra um terminal e rode esse comando."
}

# Um repositório de terceiros com erro (PPA que mudou de nome, chave vencida)
# faz o apt-get update sair com erro mesmo quando as listas do Ubuntu
# atualizaram. Não aceitamos a mudança por você: seguimos, e quem decide é o
# apt-get install logo depois. Falha de senha para aqui e não culpa o repositório.
atualizar_listas() {
  local codigo=0
  set +e
  rodar_sudo apt-get update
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
  REPO_COM_ERRO=1
}

instalar() {
  local codigo=0
  set +e
  rodar_sudo DEBIAN_FRONTEND=noninteractive apt-get install -y "$@"
  codigo=$?
  set -e
  if [ "$codigo" -eq 0 ]; then
    return 0
  fi
  if [ "$codigo" -eq 1 ]; then
    sem_senha "sudo apt-get install -y $*"
  fi
  if [ "${REPO_COM_ERRO:-0}" -eq 1 ]; then
    erro "Não consegui instalar: $*. Arrume ou desligue o repositório da linha E: acima (sudo apt-get update mostra qual é) e rode de novo."
  fi
  erro "Não consegui instalar: $*."
}

# LAUDO_TESTE_FALHA só existe para o teste. Sai antes de mexer na placa.
if [ "${LAUDO_TESTE_FALHA:-}" != "" ]; then
  LAUDO_TESTE_SUDO=1
  case "$LAUDO_TESTE_FALHA" in
    update)
      atualizar_listas
      if [ "${REPO_COM_ERRO:-0}" -eq 1 ]; then
        printf '%s\n' "REPO_COM_ERRO"
      fi
      exit 0
      ;;
    instalar)
      REPO_COM_ERRO="${LAUDO_TESTE_REPO:-0}"
      instalar ${LAUDO_TESTE_PACOTES:-glmark2-drm vkmark}
      exit 0
      ;;
    *)
      erro "Teste interno desconhecido."
      ;;
  esac
fi

if ! env -u PYTHONHOME -u PYTHONPATH -u LD_LIBRARY_PATH python3 - "$ROOT" "${BDF_FLAG[@]}" <<'PYGPU'
import sys
sys.path.insert(0, sys.argv[1])
import gerar_laudo_gpu as g
try:
    card = g.find_amdgpu_card(sys.argv[3] if len(sys.argv) > 3 else None)
    print("Placa selecionada:", card["pci_bdf"], card["device_id"])
except RuntimeError as exc:
    print(str(exc), file=sys.stderr)
    sys.exit(2)
PYGPU
then
  exit 2
fi

info "1. Programas"
if ! universo_ligado; then
  erro "O Universe não está habilitado. Configure os pacotes necessários antes de rodar; este script não altera repositórios."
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

if ! command -v python3 >/dev/null 2>&1; then
  erro "O python3 não ficou disponível."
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
  sudo usermod -aG render,video "$USER"
  aviso "Pronto. Saia da sessão, entre de novo e rode o mesmo comando outra vez."
  aviso "Sem isso o sistema não deixa ler a placa."
  exit 1
fi
ok "Você já está nos grupos render e video."

info "3. Arquivo do teste de memória"
BAIXEI=0
if [ ! -f "$TAR_PATH" ]; then
  info "Baixando o teste de memória oficial..."
  if ! curl -fL --retry 3 --retry-delay 2 -o "${TAR_PATH}.parcial" "$TAR_URL"; then
    rm -f "${TAR_PATH}.parcial"
    erro "Não consegui baixar o teste de memória."
  fi
  mv "${TAR_PATH}.parcial" "$TAR_PATH"
  BAIXEI=1
fi
REAL="$(sha256sum "$TAR_PATH" | awk '{print $1}')"
if [ "$REAL" != "$TAR_SHA" ]; then
  if [ "$BAIXEI" -eq 1 ]; then
    rm -f "$TAR_PATH"
  fi
  erro "O arquivo do teste de memória não confere. Parei para não usar um arquivo errado."
fi
ok "O arquivo do teste de memória confere."

info "4. Conferência da máquina, sem ligar a placa"
set +e
env -u PYTHONHOME -u PYTHONPATH -u LD_LIBRARY_PATH python3 "$ROOT/gerar_laudo_gpu.py" "${BDF_FLAG[@]}" \
  --autoteste-linux \
  --memtest-tar "$TAR_PATH" \
  | tee "$ROOT/resultado-autoteste.txt"
CODIGO="${PIPESTATUS[0]}"
set -e
if [ "$CODIGO" -ne 0 ]; then
  aviso "mande o arquivo resultado-autoteste.txt"
  exit "$CODIGO"
fi

if [ "$MODO" != "laudo" ]; then
  ok "autoteste OK — para rodar o laudo completo: bash laudo-gpu.sh --laudo"
  exit 0
fi

ok "autoteste OK. Vou preparar o laudo completo."

info "5. Seus dados e as fotos"
PROV_FLAG=()
if [ -f "$ROOT/proveniencia.json" ]; then
  PROV_FLAG=(--proveniencia "$ROOT/proveniencia.json")
else
  aviso "Não há proveniencia.json. Compra, preço, nota, caixa e mineração saem como não informado. Nada foi preenchido no seu lugar."
fi

if [ ! -d "$ROOT/fotos" ]; then
  mkdir -p "$ROOT/fotos"
fi
if [ ! -f "$ROOT/fotos/LEIA-ME.txt" ]; then
  cat > "$ROOT/fotos/LEIA-ME.txt" <<'EOF'
Coloque nesta pasta as fotos, se você tiver, com estes nomes:

frente.jpg
verso.jpg
serial.jpg
caixa.jpg
nota.jpg

Sem o arquivo, o laudo diz que a foto não foi anexada.
EOF
fi

TEM_FOTO=0
for nome in frente verso serial caixa nota; do
  for ext in jpg jpeg png; do
    if [ -f "$ROOT/fotos/${nome}.${ext}" ]; then
      TEM_FOTO=1
    fi
  done
done

if [ "$TEM_FOTO" -eq 0 ]; then
  aviso "Não há fotos em fotos/."
  if [ ! -t 0 ]; then
    erro "Rode num terminal e responda se quer continuar sem fotos."
  fi
  printf '%s' "${AMARELO}Quer continuar sem fotos? Digite s para sim ou n para não: ${RESET}"
  read -r RESPOSTA
  case "$RESPOSTA" in
    s|S|sim|SIM) aviso "Sigo sem fotos." ;;
    *) erro "Parei. Coloque as fotos em fotos/ e rode de novo: bash laudo-gpu.sh --laudo" ;;
  esac
fi

info "6. Laudo completo (15 minutos). Não desligue o servidor."
STAMP="$(date +%Y%m%d-%H%M%S)"
SAIDA="${HOME}/laudos-meklaudo/${STAMP}"
set +e
env -u PYTHONHOME -u PYTHONPATH -u LD_LIBRARY_PATH python3 "$ROOT/gerar_laudo_gpu.py" "${BDF_FLAG[@]}" \
  --duracao-min 15 \
  --memtest-tar "$TAR_PATH" \
  "${PROV_FLAG[@]}" \
  --fotos "$ROOT/fotos" \
  --saida "$SAIDA"
CODIGO=$?
set -e
if [ "$CODIGO" -ne 0 ]; then
  if [ -f "$SAIDA/laudo.html" ]; then
    aviso "O laudo parcial está em: $SAIDA/laudo.html"
  fi
  erro "O laudo não concluiu."
fi
ok "O laudo completo está em: $SAIDA/laudo.html"
ok "A página pública está em: $SAIDA/publico/laudo-vitrine.html"
