"""Dossiers PDF synthétiques (J2) : vérité terrain et générateur `scripts/generate_synthetic.py`.

La vérité terrain est vérifiée contre les règles sans dépendance externe. Les tests du
générateur exigent reportlab, Pillow et pypdf (`scripts/requirements.txt`) : ils sont
ignorés si ces bibliothèques manquent. Le texte est lu avec pypdf, pas avec Docling.
"""
import importlib.util
import json
import sys
from pathlib import Path

import pytest

from api.models.schemas import DocumentType
from api.services.docling_client import _classify_type
from evaluation.run import evaluate

_RACINE = Path(__file__).resolve().parents[1]
_VERITE = _RACINE / "data" / "synthetic" / "verite_terrain.json"
_SCRIPT = _RACINE / "scripts" / "generate_synthetic.py"


def _dataset() -> dict:
    return json.loads(_VERITE.read_text(encoding="utf-8"))


def _rendu(cas: dict, piece: str) -> str:
    return cas.get("rendu", {}).get(piece, "natif")


def test_verite_terrain_couvre_d01_a_d12():
    assert [c["id"] for c in _dataset()["cases"]] == [f"D{i:02d}" for i in range(1, 13)]


def test_verite_terrain_coherente_avec_les_regles():
    """Les résultats attendus sont ceux que les règles produisent sur les valeurs imprimées."""
    report = evaluate(_dataset())
    ko = [c.id for c in report.cases if not (c.decision_ok and c.review_ok and c.anomalies_ok)]
    assert ko == []
    assert report.false_auto_accept == 0


def _generateur():
    pytest.importorskip("reportlab")
    pytest.importorskip("PIL")
    if "generate_synthetic" not in sys.modules:
        spec = importlib.util.spec_from_file_location("generate_synthetic", _SCRIPT)
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module  # requis par les dataclasses du script
        spec.loader.exec_module(module)
    return sys.modules["generate_synthetic"]


def _texte(chemin: Path) -> str:
    pypdf = pytest.importorskip("pypdf")
    return "\n".join(page.extract_text() or "" for page in pypdf.PdfReader(chemin).pages)


@pytest.fixture(scope="module")
def generes(tmp_path_factory):
    gen = _generateur()
    sortie = tmp_path_factory.mktemp("synthetic")
    gen.generer(_dataset(), sortie)
    return gen, sortie


def test_pieces_presentes_et_absentes(generes):
    gen, sortie = generes
    dataset = _dataset()
    for cas in dataset["cases"]:
        attendus = {
            nom for piece, nom in gen.FICHIERS.items()
            if gen.champs_piece(dataset, cas, piece) is not None
        }
        fichiers = sorted((sortie / cas["id"]).glob("*.pdf"))
        assert {f.name for f in fichiers} == attendus, cas["id"]
        # Signature contrôlée par l'API à l'upload
        assert all(f.read_bytes().startswith(b"%PDF-") for f in fichiers)


def test_pieces_natives_lisibles_et_bien_classees(generes):
    """Chaque pièce native porte ses valeurs et se classe dans le bon type par mots-clés."""
    gen, sortie = generes
    dataset = _dataset()
    n_natives = 0
    for cas in dataset["cases"]:
        for piece, nom in gen.FICHIERS.items():
            champs = gen.champs_piece(dataset, cas, piece)
            if champs is None or _rendu(cas, piece) != "natif":
                continue
            texte = _texte(sortie / cas["id"] / nom)
            assert "DOCUMENT FICTIF" in texte
            assert _classify_type(texte) == DocumentType(piece), f"{cas['id']}/{nom}"
            for champ, valeur in champs.items():
                if valeur is not None:
                    assert gen.formater(valeur) in texte, f"{cas['id']}/{nom} : {champ}"
            n_natives += 1
    assert n_natives == 39  # 44 pièces, dont 5 scans


def test_valeurs_propres_a_chaque_cas(generes):
    _, sortie = generes
    assert "Nom : Sarr" in _texte(sortie / "D03" / "cni.pdf")
    assert "30/11/2000" in _texte(sortie / "D04" / "cni.pdf")
    assert "Année d'obtention : 2099" in _texte(sortie / "D05" / "releve.pdf")
    assert "12 avenue des Baobabs Thiès" in _texte(sortie / "D08" / "quittance.pdf")
    assert "Prénom : Aminata" in _texte(sortie / "D10" / "releve.pdf")
    assert "Moyenne générale 13,50" in _texte(sortie / "D01" / "releve.pdf")


def test_scans_sans_couche_texte(generes):
    """Les pièces « scan » ne contiennent qu'une image : leur lecture exige l'OCR."""
    pypdf = pytest.importorskip("pypdf")
    gen, sortie = generes
    scans = [
        sortie / cas["id"] / nom
        for cas in _dataset()["cases"]
        for piece, nom in gen.FICHIERS.items()
        if _rendu(cas, piece) != "natif"
    ]
    assert len(scans) == 5  # D07 (4 pièces) + formulaire de D12
    for chemin in scans:
        page = pypdf.PdfReader(chemin).pages[0]
        assert (page.extract_text() or "").strip() == ""
        assert len(page.images) == 1


def test_generation_reproductible(tmp_path):
    gen = _generateur()
    dataset = _dataset()
    premiers = gen.generer(dataset, tmp_path / "a", {"D12"})
    seconds = gen.generer(dataset, tmp_path / "b", {"D12"})
    assert [p.name for p in premiers] == [p.name for p in seconds]
    for a, b in zip(premiers, seconds, strict=True):
        assert a.read_bytes() == b.read_bytes(), a.name


def test_piece_absente_supprimee_a_la_regeneration(tmp_path):
    gen = _generateur()
    dataset = _dataset()
    (tmp_path / "D02").mkdir()
    reste = tmp_path / "D02" / "cni.pdf"
    reste.write_bytes(b"%PDF-ancien")
    gen.generer(dataset, tmp_path, {"D02"})
    assert not reste.exists()


def test_rendu_inconnu_refuse(tmp_path):
    gen = _generateur()
    dataset = _dataset()
    dataset["cases"] = [{**dataset["cases"][0], "rendu": {"piece_identite": "photo"}}]
    with pytest.raises(ValueError, match="rendu inconnu"):
        gen.generer(dataset, tmp_path)
