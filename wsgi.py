"""Point d'entrée pour l'hébergement (Render, Railway…) : gunicorn wsgi:app"""
from app import app, boot

boot()
