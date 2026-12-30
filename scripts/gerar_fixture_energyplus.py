"""Regera tests/fixtures/energyplus_real com uma simulação curta e real.

Roda o EnergyPlus 9.4 sobre o modelo FAURB, só com ATELIE1, de 5 a 8 de
janeiro de 2015. Os quatro dias viram linhas da planilha: o "descarte de
aquecimento" do pós-processamento cai nos dois SizingPeriod:DesignDay que o
ESO traz antes do RunPeriod. Guarda as saídas que os testes de contrato leem
(o ESO só com a zona e o ambiente externo) e um MANIFESTO.json com a origem.

    .venv/bin/python scripts/gerar_fixture_energyplus.py

Precisa do EnergyPlus 9.4 instalado; os testes que leem a fixture não.
"""

import gzip
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from confortimetro.config import energy_path_version, find_energy_path  # noqa: E402
from confortimetro.idf.processor import write_idf_fields  # noqa: E402

DESTINO = ROOT / "tests" / "fixtures" / "energyplus_real"
SOURCE = ROOT / "examples" / "idf" / "FAURB" / "FAURB_PTHP_ENTORNO.idf"
EPW = ROOT / "examples" / "epw" / "BRA_RS_Camaqua.869890_INMET.epw"
ROOM = "ATELIE1"
MODULE = "COMPLETE"
# Saídas que os testes leem. O resto (sql, csv, eio, mtr) fica de fora: só pesa.
ARQUIVOS = ["eplusout.eso", "eplusout.err", "eplusout.end", "eplustbl.csv",
            f"{ROOM}.xlsx", "ESTATISTICAS.xlsx", "configs.json", "modelo.idf"]
# Texto grande vai em gzip; os testes descomprimem numa cópia em tmp_path.
COMPRIMIDOS = {"modelo.idf", "eplustbl.csv"}


def reduzir_eso(origem: Path, destino: Path, room: str):
    """Copia o ESO só com as variáveis da zona e do ambiente externo.

    O modelo tem 16 zonas e o ESO inteiro passa de 6 MB. Os registros de tempo
    (ids 1 a 6) ficam todos; das variáveis, as do `Environment` e as que citam a
    zona no nome da chave. As linhas mantidas saem byte a byte do original.
    """
    kept = set()
    with open(origem, encoding="latin-1", newline="") as src, \
            gzip.open(destino, "wt", encoding="latin-1", newline="") as dst:
        dictionary = True
        for number, line in enumerate(src):
            if number == 0:
                dst.write(line)
                continue
            if dictionary:
                if line.startswith("End of Data Dictionary"):
                    dictionary = False
                    dst.write(line)
                    continue
                fields = line.split(",")
                ident = int(fields[0])
                if ident <= 6 or fields[2] == "Environment" or room in fields[2]:
                    kept.add(fields[0])
                    dst.write(line)
                continue
            ident = line.split(",", 1)[0].strip()
            if ident in kept or not ident.isdigit():
                dst.write(line)  # registros mantidos e as linhas finais (End of Data, contagem)


def main():
    energy = find_energy_path()
    if not energy:
        print("EnergyPlus 9.4 não encontrado; defina ENERGYPLUS_DIR.", file=sys.stderr)
        return 1

    work = Path(tempfile.mkdtemp(prefix="ambiens-fixture-"))
    model = work / "fixture.idf"
    output = work / "run"
    write_idf_fields(str(SOURCE), str(model), {
        ("RunPeriod", 0): {1: "1", 2: "5", 3: "2015", 4: "1", 5: "8", 6: "2015", 7: "Monday"},
    })
    subprocess.run([sys.executable, str(ROOT / "cli.py"),
                    "--set", f"idf_path={model}",
                    "--set", f"epw_path={EPW}",
                    "--set", f"energy_path={energy}",
                    "--set", f"output_path={output}",
                    "--set", f"module_type={MODULE}",
                    "--set", f'rooms=["{ROOM}"]'], cwd=ROOT, check=True,
                   # Dados da aplicação em pasta própria: sem a conta do Drive
                   # conectada, a CLI não envia a execução de teste para a nuvem.
                   env={**os.environ, "AMBIENS_DATA_DIR": str(work / "dados")})

    if DESTINO.exists():
        shutil.rmtree(DESTINO)
    DESTINO.mkdir(parents=True)
    for name in ARQUIVOS:
        if name == "eplusout.eso":
            reduzir_eso(output / name, DESTINO / f"{name}.gz", ROOM)
        elif name in COMPRIMIDOS:
            with open(output / name, "rb") as src, gzip.open(DESTINO / f"{name}.gz", "wb") as dst:
                shutil.copyfileobj(src, dst)
        else:
            shutil.copy(output / name, DESTINO / name)

    # Caminhos da máquina não entram no repositório: a fixture aponta para si mesma.
    config = json.loads((DESTINO / "configs.json").read_text(encoding="utf-8"))
    for key in list(config):
        if isinstance(config[key], str) and (str(work) in config[key] or config[key].startswith("/")):
            config[key] = ""
    config["_idf_path"] = "modelo.idf"
    (DESTINO / "configs.json").write_text(json.dumps(config, indent=2, ensure_ascii=False),
                                          encoding="utf-8")

    manifest = {
        "gerado_em": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "energyplus": energy_path_version(energy),
        "plataforma": platform.system(),
        "modelo": str(SOURCE.relative_to(ROOT)),
        "clima": str(EPW.relative_to(ROOT)),
        "run_period": "2015-01-05 a 2015-01-08",
        "zona": ROOM,
        "module_type": MODULE,
        "arquivos": ARQUIVOS,
    }
    (DESTINO / "MANIFESTO.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False),
                                            encoding="utf-8")
    shutil.rmtree(work)
    print(f"Fixture gravada em {DESTINO}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
