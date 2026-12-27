# Wasla Oujda — Routage prédictif multimodal en temps réel

**Sujet :** Optimisation temps réel du transport urbain multimodal par IA et Event-Driven Architecture :
Conception d'un moteur de routage prédictif pour la fluidification des déplacements quotidiens (Oujda).

## Lancer le projet (Windows, VS Code)
1. Décompresser le zip, puis ouvrir le dossier `wasla-oujda` dans VS Code (le dossier qui contient `app.py`).
2. Double-cliquer sur `lancer.bat`, **ou** dans le terminal de VS Code :
   ```bash
   python -m venv venv
   venv\Scripts\activate
   pip install -r requirements.txt
   python app.py
   ```
3. Ouvrir **http://localhost:5000**. Le premier lancement entraîne le modèle IA (quelques secondes).

Comptes de démonstration (ou boutons « Accès rapide ») :
- Usager : `usager` / `usager123`
- Opérateur (centre de régulation) : `operateur` / `operateur123`

## Fonctionnalités
| Espace | Page | Ce qu'elle montre |
|---|---|---|
| Usager | Accueil | Recherche rapide, trafic prévu par l'IA sur 24 h, ville en direct |
| Usager | Planifier un trajet | 3 itinéraires (IA, transport public, taxi), carte, étapes, « Pourquoi cet itinéraire ? », meilleure heure de départ |
| Tous | Carte temps réel | Bus en mouvement, trafic par tronçon, incidents, signalement par l'usager |
| Opérateur | Centre de contrôle | KPI, flux d'événements en direct, publication d'incidents et de météo, alertes usagers |
| Opérateur | Prédiction IA | Métriques du modèle, importance des variables, prévisions 24 h par zone, simulateur « Et si… » |
| Opérateur | Architecture événementielle | Producteurs → topics → consommateurs en direct, chaîne de réaction d'un incident |
| Opérateur | Évaluation | Calcul classique vs routage prédictif sur 220 trajets simulés |

**Démo de l'alerte temps réel :** connecté en usager, planifiez un trajet. Dans une autre fenêtre (navigation privée),
connectez-vous en opérateur → Centre de contrôle → « Simuler un accident sur ce trajet ». L'usager reçoit l'alerte.

## Architecture du code
```
app.py               Serveur Flask : pages, API JSON, flux temps réel (Server-Sent Events)
core/network.py      Réseau d'Oujda : lieux, lignes de bus, grands taxis, petits taxis, marche
core/ai.py           Modèle IA (Gradient Boosting) de prédiction de la congestion
core/routing.py      Moteur de routage : Dijkstra multimodal dépendant du temps
core/events.py       Bus d'événements (pub/sub), consommateurs, simulateur de producteurs
core/evaluation.py   Comparaison calcul classique / routage prédictif
core/db.py           SQLite : comptes et historique des trajets
templates/, static/  Interface (Leaflet pour les cartes, Chart.js pour les graphiques)
```

## Limites (à dire honnêtement au jury)
- Les données de circulation, les positions GPS et l'historique d'entraînement sont **simulés**.
- Lignes de bus, coordonnées et tarifs sont **indicatifs** (modifiables dans `core/network.py`).
- Les tracés sont des lignes droites entre arrêts, pas le tracé exact des rues.
- Le bus d'événements est en mémoire ; en production, il serait remplacé par Apache Kafka (même logique pub/sub).
- La carte de fond (OpenStreetMap / CARTO) nécessite une connexion Internet.
