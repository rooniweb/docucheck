"""Génère les dossiers PDF synthétiques (100 % fictifs) du jalon J2.

Usage, depuis la racine du dépôt :
    pip install -r scripts/requirements.txt
    python scripts/generate_synthetic.py                  # D01 à D12 → data/synthetic/
    python scripts/generate_synthetic.py --dossiers D03 D07 --sortie /tmp/synth

Les valeurs imprimées viennent de `data/synthetic/verite_terrain.json` (même format que
`evaluation/cases/regles_v1.json`) : ce fichier est donc à la fois la recette des PDF et
la vérité terrain de l'évaluation bout en bout. Chaque pièce est rendue :

- en PDF natif (`natif`, par défaut) : texte vectoriel, extractible sans OCR ;
- en scan simulé (`scan_degrade`, `scan_tres_degrade`) : la page est dessinée en image,
  inclinée, floutée, bruitée et compressée en JPEG, puis insérée dans un PDF sans couche
  texte. Docling doit alors passer par l'OCR.

La génération est déterministe : mêmes entrées et mêmes versions de bibliothèques,
mêmes octets (bruit tiré d'un générateur initialisé par dossier et par pièce).
"""
from __future__ import annotations

import argparse
import io
import json
import random
import zlib
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import reportlab
from PIL import Image, ImageDraw, ImageFilter, ImageFont
from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

RACINE = Path(__file__).resolve().parent.parent
VERITE_PAR_DEFAUT = RACINE / "data" / "synthetic" / "verite_terrain.json"
SORTIE_PAR_DEFAUT = RACINE / "data" / "synthetic"

# Nom de fichier de chaque type de pièce (identique au harnais d'évaluation)
FICHIERS: dict[str, str] = {
    "formulaire_inscription": "formulaire.pdf",
    "piece_identite": "cni.pdf",
    "releve_notes": "releve.pdf",
    "justificatif_domicile": "quittance.pdf",
}

LARGEUR, HAUTEUR = A4  # points

# Police Bitstream Vera, fournie avec reportlab : accents français, rendu identique
# dans les PDF natifs et dans les scans simulés.
_DOSSIER_POLICES = Path(reportlab.__file__).parent / "fonts"
_POLICES = {False: ("DocuVera", "Vera.ttf"), True: ("DocuVera-Gras", "VeraBd.ttf")}

_MENTION_FICTIF = "DOCUMENT FICTIF — SPÉCIMEN GÉNÉRÉ POUR LES TESTS DE DOCUCHECK"
_PIED_DE_PAGE = "Aucune donnée réelle — généré par scripts/generate_synthetic.py"

# Notes du relevé (moyenne arithmétique : 13,50, valeur de `moyenne` dans la base)
_NOTES = [
    ("Mathématiques", 14.0),
    ("Physique-Chimie", 12.5),
    ("Français", 13.0),
    ("Anglais", 15.0),
    ("Philosophie", 13.0),
]


@dataclass(frozen=True)
class Texte:
    x: float
    y: float  # ligne de base, en points depuis le haut de la page
    texte: str
    taille: float = 11
    gras: bool = False


@dataclass(frozen=True)
class Trait:
    x1: float
    y1: float
    x2: float
    y2: float


Element = Texte | Trait


@dataclass(frozen=True)
class Degradation:
    dpi: int
    angle: float  # degrés
    flou: float  # rayon du flou gaussien, en pixels
    bruit: float  # part des pixels tachés
    qualite_jpeg: int


DEGRADATIONS: dict[str, Degradation] = {
    "scan_degrade": Degradation(dpi=110, angle=1.2, flou=0.6, bruit=0.03, qualite_jpeg=40),
    "scan_tres_degrade": Degradation(dpi=72, angle=3.0, flou=1.2, bruit=0.10, qualite_jpeg=15),
}


# --- Valeurs ----------------------------------------------------------------------------


def formater(valeur: Any) -> str:
    """Forme imprimée d'une valeur de la vérité terrain (dates jj/mm/aaaa, décimales à virgule)."""
    if isinstance(valeur, float):
        return f"{valeur:.2f}".replace(".", ",")
    if isinstance(valeur, str) and len(valeur) == 10 and valeur[4] == valeur[7] == "-":
        try:
            return date.fromisoformat(valeur).strftime("%d/%m/%Y")
        except ValueError:
            pass
    return str(valeur)


def champs_piece(dataset: dict[str, Any], cas: dict[str, Any], piece: str) -> dict[str, Any] | None:
    """Valeurs imprimées dans une pièce ; `None` si la pièce est absente du dossier."""
    surcharge = cas.get("pieces", {}).get(piece, {})
    if surcharge is None:
        return None
    return {**dataset["base"][piece], **surcharge}


# --- Mise en page (indépendante du rendu) -----------------------------------------------


def _cadre(titre: str, sous_titre: str) -> list[Element]:
    return [
        Texte(56, 40, _MENTION_FICTIF, 8, gras=True),
        Trait(56, 48, LARGEUR - 56, 48),
        Texte(56, 100, titre, 20, gras=True),
        Texte(56, 124, sous_titre, 11),
        Trait(56, HAUTEUR - 52, LARGEUR - 56, HAUTEUR - 52),
        Texte(56, HAUTEUR - 38, _PIED_DE_PAGE, 8),
    ]


def _lignes(y: float, paires: list[tuple[str, Any]], x: float = 56) -> list[Element]:
    """Une ligne « Libellé : valeur » par paire ; les valeurs absentes ne sont pas imprimées."""
    elements: list[Element] = []
    for libelle, valeur in paires:
        if valeur is None:
            continue
        elements.append(Texte(x, y, f"{libelle} : {formater(valeur)}"))
        y += 22
    return elements


def _formulaire(c: dict[str, Any]) -> list[Element]:
    return [
        *_cadre("Formulaire d'inscription", "Université Exemple — année universitaire 2026-2027"),
        Texte(56, 170, "État civil du candidat", 13, gras=True),
        *_lignes(196, [
            ("Nom", c.get("nom")),
            ("Prénom", c.get("prenom")),
            ("Date de naissance", c.get("date_naissance")),
            ("Lieu de naissance", c.get("lieu_naissance")),
            ("Adresse", c.get("adresse")),
            ("Courriel", c.get("email")),
        ]),
        Texte(56, 350, "Candidature", 13, gras=True),
        *_lignes(376, [
            ("Formation demandée", "Licence 1 Informatique"),
            ("Dernier diplôme obtenu", c.get("diplome")),
        ]),
        Texte(56, 460, "Fait à Dakar, le 01/09/2026"),
        Texte(56, 484, "Signature du candidat : ____________________"),
    ]


def _identite(c: dict[str, Any]) -> list[Element]:
    x0, y0, x1, y1 = 56, 160, 196, 330  # emplacement de la photo, laissé vide
    return [
        *_cadre("Carte nationale d'identité", "Spécimen fictif — sans valeur officielle"),
        Trait(x0, y0, x1, y0), Trait(x1, y0, x1, y1), Trait(x1, y1, x0, y1), Trait(x0, y1, x0, y0),
        Texte(96, 250, "PHOTO", 12),
        *_lignes(180, [
            ("Nom", c.get("nom")),
            ("Prénom", c.get("prenom")),
            ("Date de naissance", c.get("date_naissance")),
            ("Lieu de naissance", c.get("lieu_naissance")),
            ("Nationalité", c.get("nationalite")),
            ("Numéro", c.get("numero_piece")),
        ], x=220),
    ]


def _releve(c: dict[str, Any]) -> list[Element]:
    annee = c.get("annee_obtention")
    sous_titre = " — ".join(
        v for v in (c.get("diplome"), f"session {annee}" if annee is not None else None) if v
    )
    elements: list[Element] = [
        *_cadre("Relevé de notes", sous_titre or "Diplôme"),
        *_lignes(170, [
            ("Établissement", c.get("etablissement")),
            ("Nom", c.get("nom")),
            ("Prénom", c.get("prenom")),
            ("Diplôme", c.get("diplome")),
            ("Année d'obtention", annee),
        ]),
    ]
    # Tableau à grille complète, pour que Docling le reconnaisse comme tableau
    lignes = [("Matière", "Note / 20"), *((m, formater(n)) for m, n in _NOTES)]
    if c.get("moyenne") is not None:
        lignes.append(("Moyenne générale", formater(c["moyenne"])))
    gauche, milieu, droite, haut, pas = 56, 316, 456, 300, 24
    bas = haut + pas * len(lignes)
    for i in range(len(lignes) + 1):
        elements.append(Trait(gauche, haut + i * pas, droite, haut + i * pas))
    for x in (gauche, milieu, droite):
        elements.append(Trait(x, haut, x, bas))
    for i, (matiere, note) in enumerate(lignes):
        gras = i == 0 or matiere == "Moyenne générale"
        y = haut + i * pas + 16
        elements += [Texte(gauche + 8, y, matiere, gras=gras), Texte(milieu + 8, y, note, gras=gras)]
    elements.append(Texte(56, bas + 40, "Décision du jury : admis"))
    return elements


def _domicile(c: dict[str, Any]) -> list[Element]:
    locataire = " ".join(v for v in (c.get("prenom"), c.get("nom")) if v) or None
    return [
        *_cadre("Quittance de loyer", "Justificatif de domicile — spécimen fictif"),
        *_lignes(170, [
            ("Bailleur", "SCI Exemple Immobilier"),
            ("Locataire", locataire),
            ("Adresse du logement", c.get("adresse")),
            ("Période", "novembre 2026"),
            ("Montant reçu", "150 000 FCFA"),
        ]),
        Texte(56, 300, "Le bailleur reconnaît avoir reçu la somme ci-dessus au titre du loyer."),
        Texte(56, 340, "Fait à Dakar, le 30/11/2026"),
    ]


MISES_EN_PAGE = {
    "formulaire_inscription": _formulaire,
    "piece_identite": _identite,
    "releve_notes": _releve,
    "justificatif_domicile": _domicile,
}


# --- Rendus -----------------------------------------------------------------------------


def _enregistrer_polices() -> None:
    for nom, fichier in _POLICES.values():
        if nom not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(TTFont(nom, str(_DOSSIER_POLICES / fichier)))


def _canevas(chemin: Path, titre: str) -> canvas.Canvas:
    # invariant=1 : ni date ni identifiant aléatoire dans le PDF (sortie reproductible)
    c = canvas.Canvas(str(chemin), pagesize=A4, invariant=1)
    c.setTitle(titre)
    c.setAuthor("DocuCheck — données fictives")
    return c


def pdf_natif(elements: list[Element], chemin: Path, titre: str) -> None:
    _enregistrer_polices()
    c = _canevas(chemin, titre)
    for el in elements:
        if isinstance(el, Texte):
            c.setFont(_POLICES[el.gras][0], el.taille)
            c.drawString(el.x, HAUTEUR - el.y, el.texte)
        else:
            c.line(el.x1, HAUTEUR - el.y1, el.x2, HAUTEUR - el.y2)
    c.showPage()
    c.save()


def image_page(elements: list[Element], dpi: int) -> Image.Image:
    """Dessine la page en niveaux de gris, à la résolution demandée."""
    k = dpi / 72
    image = Image.new("L", (round(LARGEUR * k), round(HAUTEUR * k)), 255)
    dessin = ImageDraw.Draw(image)
    polices: dict[tuple[bool, int], ImageFont.FreeTypeFont] = {}
    for el in elements:
        if isinstance(el, Texte):
            cle = (el.gras, max(6, round(el.taille * k)))
            if cle not in polices:
                polices[cle] = ImageFont.truetype(str(_DOSSIER_POLICES / _POLICES[el.gras][1]), cle[1])
            dessin.text((el.x * k, el.y * k), el.texte, font=polices[cle], fill=0, anchor="ls")
        else:
            dessin.line([(el.x1 * k, el.y1 * k), (el.x2 * k, el.y2 * k)], fill=0,
                        width=max(1, round(k)))
    return image


def degrader(image: Image.Image, d: Degradation, graine: int) -> Image.Image:
    """Inclinaison, flou, teinte du papier et taches : un scan de mauvaise qualité."""
    rng = random.Random(graine)
    image = image.rotate(d.angle, resample=Image.Resampling.BICUBIC, fillcolor=255)
    image = image.filter(ImageFilter.GaussianBlur(d.flou))
    image = image.point(lambda v: round(v * 0.88) + 18)  # papier grisé, contraste réduit
    largeur, hauteur = image.size
    tirage = Image.frombytes("L", image.size, rng.randbytes(largeur * hauteur))
    seuil = round(255 * d.bruit)
    taches = tirage.point(lambda v: 255 if v < seuil else 0)
    return Image.composite(Image.new("L", image.size, 70), image, taches)


def pdf_scan(elements: list[Element], chemin: Path, titre: str, d: Degradation, graine: int) -> None:
    image = degrader(image_page(elements, d.dpi), d, graine)
    tampon = io.BytesIO()
    image.save(tampon, format="JPEG", quality=d.qualite_jpeg)
    tampon.seek(0)
    c = _canevas(chemin, titre)
    c.drawImage(ImageReader(tampon), 0, 0, width=LARGEUR, height=HAUTEUR)
    c.showPage()
    c.save()


# --- Génération -------------------------------------------------------------------------


def generer(dataset: dict[str, Any], sortie: Path, dossiers: set[str] | None = None) -> list[Path]:
    """Écrit `sortie/<id>/<pièce>.pdf` pour chaque cas ; renvoie les chemins écrits."""
    ecrits: list[Path] = []
    for cas in dataset["cases"]:
        if dossiers and cas["id"] not in dossiers:
            continue
        repertoire = sortie / cas["id"]
        repertoire.mkdir(parents=True, exist_ok=True)
        for piece, nom_fichier in FICHIERS.items():
            chemin = repertoire / nom_fichier
            champs = champs_piece(dataset, cas, piece)
            if champs is None:
                chemin.unlink(missing_ok=True)  # pièce absente : pas de reste d'une génération antérieure
                continue
            elements = MISES_EN_PAGE[piece](champs)
            titre = f"{cas['id']} — {nom_fichier} (fictif)"
            rendu = cas.get("rendu", {}).get(piece, "natif")
            if rendu == "natif":
                pdf_natif(elements, chemin, titre)
            elif rendu in DEGRADATIONS:
                graine = zlib.crc32(f"{cas['id']}/{piece}".encode())
                pdf_scan(elements, chemin, titre, DEGRADATIONS[rendu], graine)
            else:
                raise ValueError(f"{cas['id']} : rendu inconnu « {rendu} » pour {piece}")
            ecrits.append(chemin)
    return ecrits


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--verite", type=Path, default=VERITE_PAR_DEFAUT,
                        help="Fichier de vérité terrain (défaut : data/synthetic/verite_terrain.json)")
    parser.add_argument("--sortie", type=Path, default=SORTIE_PAR_DEFAUT,
                        help="Répertoire de sortie (défaut : data/synthetic)")
    parser.add_argument("--dossiers", nargs="*", default=None, help="Identifiants à générer, ex. D03 D07")
    args = parser.parse_args(argv)

    dataset = json.loads(args.verite.read_text(encoding="utf-8"))
    ecrits = generer(dataset, args.sortie, set(args.dossiers) if args.dossiers else None)
    n_dossiers = len({p.parent for p in ecrits})
    print(f"{n_dossiers} dossiers, {len(ecrits)} pièces écrites dans {args.sortie}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
