#!/usr/bin/env bash
# Grava o commit fixo e os SHA-256 do laudo público. Não cria repositório,
# não dá push e não fala com o GitHub.
#
# Faça isto só depois que Julianofg/meklaudo-laudo-linux existir e o commit
# informado já contiver estes mesmos gerar_laudo_gpu.py e laudo_seguranca.py:
#
#   bash preparar-publicacao.sh <commit de 40 hex do gerador>
#
# Isso altera laudo-vendedor.sh e o SHA-256 dele em RODAR-NO-UBUNTU.md.
# Commit seguinte: use o hash desse commit no lugar de COMMIT_DO_SCRIPT
# na URL de download do laudo-vendedor.sh. O gerador continua no commit
# passado aqui, que é o anterior.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
COMMIT="${1:-}"

if ! printf '%s' "$COMMIT" | grep -Eq '^[0-9a-f]{40}$'; then
  printf '%s\n' "Uso: bash preparar-publicacao.sh <commit de 40 hex do gerador já publicado>" >&2
  exit 2
fi
if [ "$COMMIT" = "0000000000000000000000000000000000000000" ]; then
  printf '%s\n' "Quarenta zeros é o placeholder. Passe o commit público de verdade." >&2
  exit 2
fi

HASH_GERAR="$(sha256sum "$ROOT/gerar_laudo_gpu.py" | awk '{print $1}')"
HASH_SEG="$(sha256sum "$ROOT/laudo_seguranca.py" | awk '{print $1}')"

python3 - "$ROOT/laudo-vendedor.sh" "$COMMIT" "$HASH_GERAR" "$HASH_SEG" <<'PY'
import pathlib, sys
caminho, commit, gerar, seguranca = sys.argv[1:]
texto = pathlib.Path(caminho).read_text(encoding="utf-8")
substituir = {
    "REF_GERADOR": commit,
    "HASH_GERAR": gerar,
    "HASH_SEGURANCA": seguranca,
}
linhas = []
vistos = set()
for linha in texto.splitlines(keepends=True):
    nova = linha
    for chave, valor in substituir.items():
        prefixo = chave + '="'
        if linha.startswith(prefixo):
            nova = prefixo + valor + '"\n'
            vistos.add(chave)
    linhas.append(nova)
faltam = set(substituir) - vistos
if faltam:
    raise SystemExit("Não achei no script: " + ", ".join(sorted(faltam)))
pathlib.Path(caminho).write_text("".join(linhas), encoding="utf-8")
PY

DIGEST="$(sha256sum "$ROOT/laudo-vendedor.sh" | awk '{print $1}')"

python3 - "$ROOT/RODAR-NO-UBUNTU.md" "$DIGEST" <<'PY'
import pathlib, re, sys
caminho, digest = sys.argv[1:]
texto = pathlib.Path(caminho).read_text(encoding="utf-8")
novo, n = re.subn(
    r"(O SHA-256 desse arquivo é:\n\n```text\n)(?:[0-9a-f]{64}|SUBSTITUIR_SHA256_LAUDO_VENDEDOR)",
    r"\g<1>" + digest,
    texto,
    count=1,
)
if n != 1:
    raise SystemExit("Não achei o bloco do SHA-256 de laudo-vendedor.sh no guia.")
pathlib.Path(caminho).write_text(novo, encoding="utf-8")
for nome in ("RODAR-NO-UBUNTU.md", "README.md"):
    arq = pathlib.Path(caminho).parent / nome
    texto = arq.read_text(encoding="utf-8")
    texto, n = re.subn(r"echo '[0-9a-f]{64}  laudo-vendedor.sh'", "echo '" + digest + "  laudo-vendedor.sh'", texto)
    if n != 1:
        raise SystemExit("Não achei a conferência automática em " + nome)
    arq.write_text(texto, encoding="utf-8")
PY

printf '%s\n' "REF_GERADOR=$COMMIT"
printf '%s\n' "HASH_GERAR=$HASH_GERAR"
printf '%s\n' "HASH_SEGURANCA=$HASH_SEG"
printf '%s\n' "SHA-256 de laudo-vendedor.sh=$DIGEST"
printf '%s\n' "Agora faça um commit só com laudo-vendedor.sh e RODAR-NO-UBUNTU.md."
printf '%s\n' "Na URL de download, troque COMMIT_DO_SCRIPT pelo hash desse commit novo."
printf '%s\n' "Este script não publicou nada."
