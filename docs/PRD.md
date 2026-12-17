# DocuCheck — Product Requirements Document (PRD)

| | |
|---|---|
| Statut | Vivant — mis à jour à chaque jalon |
| Version | 0.2 (jalon J1) |
| Document technique associé | [TRD.md](TRD.md) |

Convention de statut utilisée dans tout le document :

- **Livré** : implémenté dans le dépôt et couvert par des tests automatisés.
- **Partiel** : une partie est implémentée ; ce qui manque est précisé.
- **Prévu** : non implémenté.

---

## 1. Problème

Le contrôle d'un dossier d'inscription (formulaire, pièce d'identité, relevé de notes,
justificatif de domicile) est une tâche répétitive : vérifier que toutes les pièces sont
présentes, que l'identité est la même sur chacune, que les dates sont plausibles et que
l'adresse concorde. Fait à la main, ce contrôle est lent, peu homogène d'un agent à l'autre
et difficile à justifier après coup (« pourquoi ce dossier a-t-il été refusé ? »).

Une automatisation naïve (« le modèle dit conforme ») pose le problème inverse : des
décisions opaques, impossibles à auditer, et des erreurs de l'IA (OCR, hallucination) qui
passent sans contrôle.

DocuCheck vise un **traitement automatique des cas simples, une revue humaine ciblée des
cas douteux, et une traçabilité complète** de chaque décision jusqu'à l'extrait source.

## 2. Utilisateurs

| Persona | Besoin principal |
|---|---|
| **Agent de scolarité (valideur)** | Ne traiter que les dossiers douteux ; voir immédiatement l'anomalie, la pièce, la page et l'extrait concerné ; trancher en un geste. |
| **Responsable des admissions** | Suivre les volumes (automatique / revue / erreurs), régler le seuil de confiance, connaître la fiabilité réelle du système. |
| **Auditeur / conformité** | Reconstituer qui a décidé quoi, quand, sur quelle base, et vérifier que l'historique n'a pas été altéré. |
| **Administrateur technique** | Déployer la pile en auto-hébergement, choisir le modèle (local ou API), suivre coûts et latence. |
| **Candidat** (indirect) | Être traité vite et de façon équitable ; pas d'accès direct à l'outil dans le périmètre actuel. |

## 3. Objectifs et non-objectifs

**Objectifs**

1. Décider automatiquement des dossiers sans ambiguïté, avec un score de confiance explicite.
2. Router tout dossier douteux vers une file de validation humaine, priorisée.
3. Rendre chaque décision explicable et auditable (provenance + piste d'audit inaltérable en pratique).
4. Mesurer la fiabilité de façon reproductible avant d'élargir l'automatisation.
5. Pouvoir traiter d'autres types de dossiers (ex. KYC générique) sans réécrire le pipeline.
6. Rester déployable en auto-hébergement, avec un modèle local possible.

**Non-objectifs**

- Détection de fraude documentaire (faux documents, retouches d'image, contrôle de MRZ).
- Décision finale sans humain sur les cas douteux.
- Portail candidat, messagerie, gestion des admissions au-delà du contrôle de complétude/cohérence.

## 4. Périmètre

**Dans le périmètre** : ingestion de PDF (natifs et scannés), parsing Docling, classification
des pièces, extraction structurée par LLM, règles de complétude et de cohérence,
décision pondérée, file de revue, piste d'audit, évaluation, métriques de coût et latence,
déploiement Docker Compose.

**Hors périmètre** (à ce stade) : authentification SSO, multi-établissement (multi-tenant),
interface web dédiée aux valideurs (l'API et l'OpenAPI `/docs` en tiennent lieu), signature
électronique, archivage légal à valeur probante.

## 5. Exigences fonctionnelles (MoSCoW)

### Must have

| ID | Exigence | Statut |
|---|---|---|
| F-01 | Soumettre un dossier par upload multipart ou par référence de fichiers (webhook) | **Livré** |
| F-02 | Parser chaque pièce (Docling Serve, OCR) et classer son type | **Livré** (classification par mots-clés) — client aligné sur l'API v1 de Docling Serve (sorties JSON + texte), testé sur une réponse au format officiel ; pas encore exécuté contre un serveur réel |
| F-03 | Extraire les champs candidat en JSON validé par schéma (LLM via LiteLLM) | **Livré** |
| F-04 | Contrôler la complétude (pièces obligatoires) | **Livré** |
| F-05 | Contrôler la cohérence inter-pièces (nom, prénom, date de naissance, adresse, année de diplôme) | **Livré** — comparaison des noms insensible aux accents/tirets/espaces depuis J1 |
| F-06 | Produire une décision (conforme / incomplet / à vérifier) et un score de confiance [0,1] | **Livré** |
| F-07 | Router en revue humaine tout dossier sous le seuil de confiance ou « à vérifier » | **Livré** (J1) |
| F-08 | File de revue consultable, triée par confiance croissante | **Livré** (J1) — `GET /reviews` |
| F-09 | Décision du valideur enregistrée avec identité, horodatage et commentaire ; commentaire obligatoire en cas de dérogation à la décision automatique | **Livré** (J1) — identité déclarative, sans authentification |
| F-10 | Piste d'audit append-only de chaque étape (réception, parsing, extraction, vérification, décision, revue) | **Livré** (J1) |
| F-11 | Détection d'altération de la piste d'audit | **Livré** (J1) — chaîne de hash SHA-256 par dossier |
| F-12 | Provenance : chaque valeur extraite et chaque anomalie renvoient à la pièce, la page, la position et l'extrait source | **Livré** (J1) — rattachement déterministe par recherche de texte, dans les textes et les cellules de tableaux ; bbox en points, origine en haut à gauche |
| F-13 | Rapport par dossier : anomalies, métriques de latence, tokens, coût, modèle | **Livré** |
| F-14 | Harnais d'évaluation reproductible | **Partiel** — couche règles + décision livrée (J1) ; jeu PDF avec vérité terrain livré (J2, F-20) ; bout en bout PDF → décision prévu (J2) |

### Should have

| ID | Exigence | Statut |
|---|---|---|
| F-20 | Jeu de dossiers PDF synthétiques (natifs + scans dégradés) avec vérité terrain | **Livré** (J2) — 12 dossiers D01–D12 (44 pièces, dont 5 scans simulés sans couche texte) générés par `scripts/generate_synthetic.py` depuis `data/synthetic/verite_terrain.json` ; pas encore passés dans Docling ni un LLM |
| F-21 | Évaluation bout en bout : précision d'extraction par champ, décision, coût, latence, par modèle | **Prévu** (J2) |
| F-22 | Score de confiance intégrant la qualité d'extraction (champs non localisés, lisibilité OCR) | **Prévu** (J2) — le signal `CHAMP_NON_LOCALISE` existe (niveau info) mais n'entre pas encore dans le score |
| F-23 | Profils de dossiers configurables (pièces requises, champs, règles) pour étendre à d'autres types (ex. KYC générique) | **Prévu** (J3) |
| F-24 | Authentification et rôles (valideur, responsable, auditeur, admin) | **Prévu** (J4) |
| F-25 | Seuil de confiance réglable par profil de dossier | **Prévu** (J3) |

### Could have

| ID | Exigence | Statut |
|---|---|---|
| F-30 | Interface web de revue (aperçu de la page avec surlignage de la bbox) | **Prévu** |
| F-31 | Notification (n8n) à l'entrée d'un dossier en file de revue | **Prévu** — le webhook n8n existe dans la pile, pas de workflow versionné |
| F-32 | Interrogation en langage naturel des dossiers traités (Open WebUI + RAG) | **Prévu** — service présent dans la pile, intégration non faite |
| F-33 | Boucle de rétroaction : les décisions des valideurs alimentent le jeu d'évaluation | **Prévu** |

### Won't have (cette version)

- Détection de faux documents, biométrie, vérification auprès de registres officiels.
- Décision automatique de rejet définitif d'un candidat.

## 6. Exigences non fonctionnelles

| ID | Exigence | Statut |
|---|---|---|
| NF-01 | Auto-hébergeable (Docker Compose), modèle local possible (Ollama) | **Livré** |
| NF-02 | Aucune donnée réelle dans le dépôt ; données de test 100 % fictives | **Livré** |
| NF-03 | Pas de fuite de détails techniques dans les erreurs API (5xx génériques, 502 pour services amont) | **Livré** (J1) |
| NF-04 | Entrées validées : identifiant de dossier, type et taille des fichiers, noms de fichiers assainis, chemins limités au répertoire de données | **Livré** (J1) |
| NF-05 | Tests automatisés exécutables sans LLM ni Docling, exécutés en CI | **Livré** |
| NF-06 | Base relationnelle partagée (PostgreSQL) pour la persistance multi-instance | **Prévu** (J4) — SQLite en J1 |
| NF-07 | Politique de rétention et purge des pièces et données personnelles | **Prévu** (J4) |
| NF-08 | Traces distribuées (OpenTelemetry) et tableau de bord coûts/latence | **Prévu** (J4) |

## 7. Critères d'acceptation (fonctionnalités J1)

**F-07 / F-08 — Routage et file de revue**

- *Étant donné* un dossier dont le score est inférieur au seuil, *quand* il est traité,
  *alors* son statut est `en_attente_revue` et il apparaît dans `GET /reviews`.
- *Étant donné* un dossier « à vérifier » dont le score dépasse le seuil, *quand* il est
  traité, *alors* il est malgré tout mis en file de revue.
- *Étant donné* plusieurs dossiers en file, *alors* `GET /reviews` les renvoie par confiance croissante.

**F-09 — Décision du valideur**

- *Quand* un valideur confirme la décision automatique, *alors* le dossier passe à `revu` sans commentaire requis.
- *Quand* un valideur contredit la décision automatique sans commentaire, *alors* l'API répond 422 et rien n'est enregistré.
- *Quand* un second valideur tente de décider sur un dossier déjà `revu`, *alors* l'API répond 409.

**F-10 / F-11 — Piste d'audit**

- *Pour tout* dossier traité, `GET /dossiers/{id}/audit` renvoie, dans l'ordre, la réception
  (avec empreinte SHA-256 de chaque pièce), le parsing et l'extraction de chaque pièce
  (avec modèle, tokens, coût, empreinte de la réponse brute), la vérification, la décision
  et, le cas échéant, la revue (avec l'acteur `reviewer:<id>`).
- *Si* un événement passé est modifié ou supprimé en base, *alors* `chain_valid` vaut `false`.
- *Si* un service amont échoue, *alors* le dossier passe à `erreur` et un événement `pipeline.erreur` est tracé.

**F-12 — Provenance**

- Chaque valeur extraite non nulle porte `found`, et si trouvée : pièce, page, bbox (si Docling la fournit) et extrait.
- Chaque anomalie d'incohérence porte la provenance des valeurs comparées sur les deux pièces.

Tous ces critères sont couverts par `tests/test_api.py`, `tests/test_store.py`, `tests/test_provenance.py` et `tests/test_decision.py`.

## 8. Métriques de succès

Les valeurs ne sont renseignées que lorsqu'elles ont été mesurées en exécutant le code.
« À mesurer » signifie que l'instrument existe ou est prévu, mais qu'aucune mesure n'a été faite.

| Métrique | Définition | Instrument | Valeur |
|---|---|---|---|
| Exactitude de la décision | Part des dossiers dont la décision automatique égale la vérité terrain | `evaluation.run` (règles) / J2 (bout en bout) | Règles : voir §8.1 ; bout en bout : à mesurer |
| Acceptations automatiques à tort | Nombre de dossiers non conformes classés `conforme` sans revue humaine — **métrique de sûreté prioritaire, cible 0** | `evaluation.run` | Règles : voir §8.1 ; bout en bout : à mesurer |
| Taux d'automatisation | Part des dossiers traités sans revue humaine | Statuts en base (`traite_auto` / total) | À mesurer (aucun volume réel) |
| Taux de dérogation des valideurs | Part des revues où la décision finale diffère de la décision automatique | Événements `revue.decision` (`derogation`) | À mesurer |
| Précision d'extraction par champ | Part des champs extraits égaux à la vérité terrain, par modèle | J2 | À mesurer |
| Taux de champs non localisés | Part des valeurs extraites introuvables dans le texte source | Événements `pipeline.extraction` | À mesurer |
| Latence par dossier | p50 / p95 du temps total, détaillé Docling / LLM | Rapport (`total_latency_ms`…) | À mesurer |
| Coût par dossier | Coût tokens moyen par modèle | Rapport (`total_cost_usd`) | À mesurer |

### 8.1 Mesures disponibles

Couche vérification + décision uniquement, sur `evaluation/cases/regles_v1.json`
(14 cas synthétiques, extractions simulées). Commande : `python -m evaluation.run`.

| Mesure | Avant correctifs J1 | Après correctifs J1 |
|---|---|---|
| Exactitude de la décision | 78,57 % | 100 % |
| Exactitude du routage | 71,43 % | 100 % |
| Précision anomalies | 76,92 % | 100 % |
| Rappel anomalies | 100 % | 100 % |
| Acceptations automatiques à tort | 0 | 0 |

Ces chiffres ne mesurent **ni l'OCR ni l'extraction LLM** ; le jeu est petit et étiqueté par
l'auteur des règles. « Avant correctifs » correspond au commit qui introduit le harnais ;
« après » au commit suivant, qui corrige les deux écarts révélés (routage de R05 et
normalisation des noms R13/R14/R16). Ce jeu sert de test de non-régression, pas d'estimation de la performance en conditions réelles.

## 9. Roadmap

| Jalon | Contenu | Statut |
|---|---|---|
| **J0 — Socle** | Pipeline Docling → LLM → règles → décision, API FastAPI, pile Docker Compose, CI | **Livré** |
| **J1 — Confiance et traçabilité** | Piste d'audit chaînée, file de revue humaine avec seuil, provenance des champs, robustesse API, harnais d'évaluation de la couche règles | **Livré** |
| **J2 — Évaluation bout en bout** | Fait : client Docling aligné sur l'API v1 de Docling Serve (lecture du DoclingDocument : textes, tableaux, page + bbox) ; générateur de dossiers PDF synthétiques (natifs + scans dégradés) avec vérité terrain. À faire : évaluation PDF → décision par modèle (Ollama vs API) ; mesures réelles de précision, coût, latence ; intégration de la qualité d'extraction au score | Partiel |
| **J3 — Extensibilité** | Profils de dossiers déclaratifs (pièces, champs, règles, seuil) ; profil « inscription » migré ; profil d'exemple « KYC générique » ; classification de pièces par profil | Prévu |
| **J4 — Production** | Authentification et rôles, PostgreSQL, rétention/purge, OpenTelemetry, workflow n8n de notification versionné, durcissement de la configuration Docker | Prévu |

## 10. Hypothèses, risques et questions ouvertes

- **Hypothèse** : les pièces arrivent en PDF ; les images seules (JPEG/PNG) ne sont pas encore acceptées par l'upload.
- **Risque** : la classification de pièces par mots-clés peut se tromper sur des documents atypiques, ce qui produit des faux « pièce manquante ». Mitigation : ces dossiers partent en revue (score bas) ; amélioration prévue en J3.
- **Risque** : sur-confiance dans le score. Le score actuel est une combinaison de signaux de règles ; il n'est pas calibré statistiquement. Mitigation : métriques J2 et taux de dérogation des valideurs.
- **Question ouverte** : un dossier `incomplet` doit-il passer par un humain ou déclencher directement une relance du candidat ? Actuellement il est routé en revue (score bas).
- **Question ouverte** : durée de conservation des pièces et des événements d'audit (à fixer avec le responsable de traitement).
