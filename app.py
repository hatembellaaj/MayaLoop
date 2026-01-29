from flask import Flask, request, jsonify
from flask_restx import Api, Resource, fields, Namespace
import uuid
import os
import subprocess
import logging
import sys
from logging import FileHandler
from gtts import gTTS


import random
import socket
import base64
from google.cloud import speech_v2
from google.cloud.speech_v2 import SpeechClient, types
from google.cloud.speech_v2.types import cloud_speech
from google.auth import default
from google.auth.transport.requests import Request
from flask_mysqldb import MySQL
import MySQLdb
from threading import Thread, Event, Lock
import re
import socket
from pydub import AudioSegment
from pydub.generators import Sine
import shutil
import unicodedata

import openai
import os

import time
import threading
import signal
import pandas as pd


import json
from difflib import SequenceMatcher
from rapidfuzz import process, fuzz
from dotenv import load_dotenv
load_dotenv()

openai.api_key = os.getenv("OPENAI_API_KEY")
OPENAI_ASSISTANT_ID = os.getenv("OPENAI_ASSISTANT_ID")
OPENAI_ASSISTANT_INTENT_ID = os.getenv("OPENAI_ASSISTANT_Intent_ID")
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()
logging.getLogger('werkzeug').setLevel(logging.ERROR)

if not openai.api_key or not OPENAI_ASSISTANT_ID or not OPENAI_ASSISTANT_INTENT_ID:
    raise RuntimeError("❌ Clé OpenAI ou Assistant ID manquant dans le fichier .env")

app = Flask(__name__)
api = Api(app, version='1.0.0', title='Maya V1 API', description='SVI et Reconnaissance de numéro Maya V1')
ns_maya = Namespace('maya', description='Maya V1 Process')
api.add_namespace(ns_maya, path='/api')

# --- Configuration propre du logger global ---
log_formatter = logging.Formatter('%(asctime)s - %(levelname)s - %(message)s')

# 🔹 Crée les handlers
console_handler = logging.StreamHandler(sys.stdout)
console_handler.setFormatter(log_formatter)
console_handler.setLevel(logging.INFO)

log_directory = './logs'
os.makedirs(log_directory, exist_ok=True)
log_file = os.path.join(log_directory, 'maya_v1.log')
file_handler = logging.FileHandler(log_file)
file_handler.setFormatter(log_formatter)
file_handler.setLevel(logging.INFO)

# 🔹 Nettoie tout logger existant avant de reconfigurer
if app.logger.hasHandlers():
    app.logger.handlers.clear()

# 🔹 Empêche la double propagation vers le logger Flask interne
app.logger.propagate = False

# 🔹 Ajoute seulement les handlers voulus
app.logger.addHandler(console_handler)
app.logger.addHandler(file_handler)
app.logger.setLevel(getattr(logging, LOG_LEVEL, logging.INFO))

app.logger.info("🔄 Logger Flask configuré (console + fichier, sans doublons).")

# Configuration des variables d'environnement
SERVER_IP = os.getenv('SERVER_IP', '127.0.0.1')
UPLOAD_FOLDER = 'recordings'
app.config['UPLOAD_FOLDER'] = UPLOAD_FOLDER
os.makedirs(UPLOAD_FOLDER, exist_ok=True)

# --- Gestion dynamique des ports RTP ---
RTP_PORT_MIN = int(os.getenv("RTP_PORT_MIN", 5020))
RTP_PORT_MAX = int(os.getenv("RTP_PORT_MAX", 5200))
port_lock = Lock()
available_ports = set(range(RTP_PORT_MIN, RTP_PORT_MAX + 1))


# --- Chargement des audios préenregistrés ---
AUDIO_PRELOAD_PATH = os.path.join(app.config['UPLOAD_FOLDER'], 'prerecorded')
os.makedirs(AUDIO_PRELOAD_PATH, exist_ok=True)

# Gestion des processus et des threads
process_threads = {}
process_lock = Lock()

# Modèle d'entrée
rtp_model = ns_maya.model('rtpModel', {
    'port': fields.Integer(required=True, description="Port RTP"),
    'address': fields.String(required=True, description="Adresse RTP")
})

maya_start_model = ns_maya.model('startRequest', {
    'id': fields.String(required=True, description="identifiant i-Reflet de l'appel"),
    'campaignId': fields.String(description="identifiant de la campagne"),
    'campaignName': fields.String(required=False, description="nom de la campagne"),
    'rtp': fields.Nested(rtp_model, required=True)
})


start_response_model = ns_maya.model('startResponse', {
    'processId': fields.String(required=True, description="identifiant unique du processus"),
    'rtp': fields.Nested(rtp_model, required=True)
})

process_response_model = ns_maya.model('processResponse', {
    'done': fields.Boolean(required=True, description="Traitement terminé ?"),
    'data': fields.Raw(description="Données du traitement")
})

error_response_model = ns_maya.model('errorResponse', {
    'message': fields.String(required=True, description="Message d'erreur")
})



def ask_intention_assistant(user_text, thread_id=None):
    if not thread_id:
        thread = openai.beta.threads.create()
        thread_id = thread.id

    # On envoie directement la demande du locataire
    openai.beta.threads.messages.create(
        thread_id=thread_id,
        role="user",
        content=user_text
    )

    run = openai.beta.threads.runs.create(
        thread_id=thread_id,
        assistant_id=OPENAI_ASSISTANT_INTENT_ID  # ✅ assistant spécialisé intentions
    )

    while True:
        run = openai.beta.threads.runs.retrieve(thread_id=thread_id, run_id=run.id)
        if run.status in ["completed", "failed", "cancelled"]:
            break
        time.sleep(1)

    if run.status != "completed":
        raise Exception(f"❌ Run failed with status: {run.status}")

    messages = openai.beta.threads.messages.list(thread_id=thread_id)
    last_message = messages.data[0].content[0].text.value
    return parse_json_response(last_message)



def process_intention_stream(process_id, client_ip, client_port, server_port, stop_event, client_code):
    try:
        app.logger.info(f"🎙 Démarrage de la collecte d’intention pour {process_id} - Client: {client_ip}:{client_port}")

        client_audio_files = get_audio_paths_for_client(client_code)

        # 🔹 Poser la question avec exemple
        question_audio = text_to_speech("Merci d’indiquer clairement votre besoin. Par exemple : "
                                        "Je n’ai plus d’eau chaude depuis hier, "
                                        "ou J’ai besoin d’une quittance de loyer.")
        inject_audio_to_rtp(os.path.join(app.config['UPLOAD_FOLDER'], question_audio), client_ip, client_port, process_id)
        update_process_history(process_id, "operator", "Demande d’intention posée")

        # 🔹 Enregistrement de la réponse
        user_text = record_and_transcribe(client_ip, client_port, process_id, stop_event, server_port,capture_duration=20, type_collecte="collecte_intention")
        update_process_history(process_id, "user", user_text or "[inconnu]")

        if not user_text:
            app.logger.warning(f"[{process_id}] ❌ Aucune transcription pour l’intention")
            update_process_status(process_id, "Termine")
            stop_event.set()
            return

        # 🔹 Analyse par OpenAI
        result = ask_intention_assistant(user_text)
        app.logger.info(f"[{process_id}] 🧠 Intention détectée : {json.dumps(result, ensure_ascii=False)}")

        categorie = result.get("categorie")
        sous_intention = result.get("sous_intention")
        resume = result.get("resume")

        # 🔹 Enregistrer en base
        connection = get_mysql_connection()
        if connection:
            try:
                with connection.cursor() as cur:
                    cur.execute("""
                        UPDATE process_status 
                        SET intention_categorie=%s, intention_sous=%s, intention_resume=%s 
                        WHERE process_id=%s
                    """, (categorie, sous_intention, resume, process_id))
                    connection.commit()
                    app.logger.info(f"[{process_id}] 💾 Intention sauvegardée en base : {categorie} / {sous_intention}")
            finally:
                connection.close()

        update_process_status(process_id, "Termine")
        stop_event.set()

    except Exception as e:
        app.logger.error(f"🔥 Erreur dans process_intention_stream [{process_id}] : {str(e)}", exc_info=True)




def ask_identity_assistant(transcribed_text, assistant_id, thread_id=None, context_text=None):
    """
    Envoie (contexte + texte dicté) à l'assistant et retourne {prenom, nom, numero} via JSON.
    """
    # 1) Crée le thread si besoin
    if not thread_id:
        thread = openai.beta.threads.create()
        thread_id = thread.id

    # 2) Construit le message unique et clair pour l'assistant
    #    -> On force une réponse JSON stricte.
    user_payload = []
    if context_text:
        user_payload.append("Historique complet des échanges (du plus ancien au plus récent) :\n" + context_text)
    if transcribed_text:
        user_payload.append("Dernière épellation/indication fournie par l'utilisateur :\n" + transcribed_text)

    user_payload.append(
        "Tâche : Déduis le PRÉNOM et le NOM probables de l'appelant (français), "
        "ainsi que le numéro client si tu peux l'inférer du contexte. "
        "Réponds UNIQUEMENT avec un JSON minifié, sans texte supplémentaire, au format : "
        '{"prenom":"...", "nom":"...", "numero":"..."} '
        '(mettre null si inconnu).'
    )

    full_text = "\n\n".join(user_payload)

    # 3) Poste le message
    openai.beta.threads.messages.create(
        thread_id=thread_id,
        role="user",
        content=full_text
    )

    # 4) Lance le run
    run = openai.beta.threads.runs.create(
        thread_id=thread_id,
        assistant_id=assistant_id
    )

    # 5) Attend la fin
    while True:
        run = openai.beta.threads.runs.retrieve(thread_id=thread_id, run_id=run.id)
        if run.status in ["completed", "failed", "cancelled"]:
            break
        time.sleep(1)

    if run.status != "completed":
        raise Exception(f"❌ Run failed with status: {run.status}")

    # 6) Récupère la dernière réponse et parse JSON
    messages = openai.beta.threads.messages.list(thread_id=thread_id)
    last_message = messages.data[0].content[0].text.value
    app.logger.info(f"📩 Réponse brute de l’assistant OpenAI : {last_message}")
    return parse_json_response(last_message)



def format_history_for_llm(process_id, max_items=30):
    """
    Récupère l'historique du process et le formate pour l'LLM.
    - Conserve l'ordre.
    - Déduplique les répétitions exactes consécutives.
    - Tronque aux max_items derniers échanges pour éviter un prompt trop long.
    """
    proc = get_process_from_db(process_id)
    history = proc.get("history", []) if proc else []

    # Dédup consécutive
    cleaned = []
    for entry in history:
        if not cleaned or cleaned[-1].get("role") != entry.get("role") or cleaned[-1].get("message") != entry.get("message"):
            cleaned.append({"role": entry.get("role", "?"), "message": entry.get("message", "")})

    # Tronque (garde la fin, la plus récente)
    if len(cleaned) > max_items:
        cleaned = cleaned[-max_items:]

    # Rend lisible et exploitable par le modèle
    lines = []
    for i, e in enumerate(cleaned, 1):
        role = e.get("role", "").strip()
        msg = str(e.get("message", "")).strip()
        lines.append(f"{i:02d}. {role}: {msg}")

    return "\n".join(lines)




def get_audio_paths_for_client(client_code):
    client_audio_path = os.path.join(AUDIO_PRELOAD_PATH, client_code)
    return {
        "welcome": os.path.join(client_audio_path, "welcome.wav"),
        "transfer": os.path.join(client_audio_path, "transfer.wav"),
        "retry_fast": os.path.join(client_audio_path, "retry_fast.wav"),
        "retry_slow": os.path.join(client_audio_path, "retry_slow.wav"),
    }


def update_process_history(process_id, role, message):
    """
    Met à jour l'historique des échanges dans la base de données.
    :param process_id: L'identifiant du processus.
    :param role: "operator" ou "user".
    :param message: Message à ajouter dans l'historique.
    """
    connection = get_mysql_connection()
    if not connection:
        app.logger.error(f"🚨 Impossible d'obtenir une connexion MySQL pour mettre à jour l'historique.")
        return

    try:
        cur = connection.cursor()
        
        # Récupérer l'historique actuel
        cur.execute("SELECT history FROM process_status WHERE process_id = %s", (process_id,))
        result = cur.fetchone()
        history = json.loads(result[0]) if result and result[0] else []  # Charger l'historique existant ou initialiser
        
        # Ajouter le nouveau message
        history.append({"role": role, "message": message})
        
        # Mise à jour en base
        cur.execute("UPDATE process_status SET history = %s WHERE process_id = %s", (json.dumps(history), process_id))
        connection.commit()
        cur.close()
        # 🔹 Afficher l'historique après mise à jour
        history_formatted = json.dumps(history, indent=2, ensure_ascii=False)
        #app.logger.info(f"📜 Historique complet après mise à jour pour le processus {process_id} :\n{history_formatted}")


    except Exception as e:
        app.logger.error(f"🔥 Erreur lors de la mise à jour de l'historique pour {process_id}: {str(e)}")
    finally:
        connection.close()

def text_to_speech(text, filename="response.wav"):
    """
    Convertit un texte en audio avec un ralentissement de la vitesse et une seconde de silence au début.
    """
    try:
        app.logger.info(f"🗣 Début de la conversion du texte en audio. Texte : {text}")

        # Ne supprimer les espaces que dans les nombres
        text = re.sub(r'(?<=\d) (?=\d)', '', text)   

        # Utilisation de gTTS pour convertir le texte en audio
        tts = gTTS(text=text, lang='fr')
        temp_mp3 = os.path.join(app.config['UPLOAD_FOLDER'], 'temp.mp3')
        tts.save(temp_mp3)

        if not os.path.exists(temp_mp3):
            app.logger.error(f"❌ Le fichier MP3 n'a pas été créé : {temp_mp3}")
            return None

        # Charger le fichier MP3
        sound = AudioSegment.from_mp3(temp_mp3)

        # Ajouter 2 secondes de silence au début
        silence_segment = AudioSegment.silent(duration=2000)  
        sound_with_silence = silence_segment + sound

        # Exporter en WAV avant ralentissement
        temp_wav = os.path.join(app.config['UPLOAD_FOLDER'], filename)
        sound_with_silence.export(temp_wav, format="wav")

        # Appliquer le ralentissement du son
        slowed_wav = f"slow_{filename}"  # ✅ Nom final du fichier ralenti (sans chemin)
        slowed_wav_path = os.path.join(app.config['UPLOAD_FOLDER'], slowed_wav)  # ✅ Chemin complet
        slow_down_audio(temp_wav, slowed_wav_path, speed_factor=0.95)  # ✅ Ralentir l'audio

        # Nettoyage des fichiers temporaires
        os.remove(temp_mp3)  
        os.remove(temp_wav)  

        app.logger.info(f"✅ Conversion terminée. Fichier généré : {slowed_wav}")
        return slowed_wav

    except Exception as e:
        app.logger.error(f"🔥 Erreur lors de la conversion texte en audio : {str(e)}")
        return None

def inject_audio_to_rtp(audio_file, ip, port, process_id):
    try:
        audio_file_path = audio_file #os.path.join(app.config['UPLOAD_FOLDER'], audio_file)
        sdp_file_path = os.path.join(app.config['UPLOAD_FOLDER'], f'{process_id}_toUseByClient.sdp')

        app.logger.info(f"Vérification de l'existence du fichier audio {audio_file_path}.")
        if not os.path.exists(audio_file_path):
            app.logger.error(f"Le fichier audio {audio_file_path} n'existe pas.")
            return

        # Commande FFmpeg pour injecter le fichier audio via RTP
        command = [
            'ffmpeg', '-re', '-i', audio_file_path, '-acodec', 'pcm_alaw',
            '-ar', '8000', '-ac', '1', '-f', 'rtp', '-payload_type', '8', f'rtp://{ip}:{port}', '-sdp_file', sdp_file_path
        ]

        app.logger.info(f"Lancement de la commande FFmpeg pour injecter l'audio via RTP.")

        # Lancement de la commande dans un subprocess
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        app.logger.info(f"[{process_id}] 📢 Commande d'injection : {' '.join(command)}")
        
        stdout, stderr = process.communicate()
        stdout_decoded = stdout.decode(errors='ignore').strip()
        stderr_decoded = stderr.decode(errors='ignore').strip()

        # 🔹 Afficher stdout seulement s’il y a du contenu utile
        if stdout_decoded:
            app.logger.debug(f"[{process_id}] 📤 FFmpeg stdout: {stdout_decoded}")

        # 🔹 FFmpeg envoie souvent ses infos sur stderr, on filtre les vraies erreurs
        if process.returncode != 0:
            app.logger.error(f"[{process_id}] ❌ FFmpeg erreur (code {process.returncode}):\n{stderr_decoded}")
        else:
            # Filtrer les longs pavés de config inutiles
            if any(word in stderr_decoded.lower() for word in ["error", "invalid", "failed"]):
                app.logger.warning(f"[{process_id}] ⚠️ FFmpeg a signalé un avertissement:\n{stderr_decoded}")
            else:
                app.logger.info(f"[{process_id}] ✅ Audio injecté avec succès via RTP (durée estimée OK)")



    except Exception as e:
        app.logger.error(f"Erreur dans inject_audio_to_rtp pour le process_id {process_id}: {str(e)}")



def generate_sdp_file(server_port, sdp_file_path):
    sdp_content = f"""v=0
o=- 0 0 IN IP4 {SERVER_IP}
s=No Name
c=IN IP4 {SERVER_IP}
t=0 0
m=audio {server_port} RTP/AVP 8
b=AS:64
a=rtpmap:8 PCMA/8000
"""
    with open(sdp_file_path, 'w') as sdp_file:
        sdp_file.write(sdp_content)


def speech_to_text_google(audio_file_path):
    """
    Envoie un fichier audio à l'API Google Cloud Speech-to-Text et récupère le texte transcrit.
    """
    try:
        app.logger.info(f"📤 Envoi du fichier audio {audio_file_path} pour transcription avec Google Speech-to-Text.")

        client = SpeechClient()
        
        # 🔹 Lire le fichier audio et l'encoder en base64
        with open(audio_file_path, "rb") as audio_file:
            audio_content = base64.b64encode(audio_file.read()).decode("utf-8")

        app.logger.info(f"✅ Fichier audio encodé en base64 avec succès.")

        # 🔹 Construire la requête pour Google Cloud
        request = cloud_speech.RecognizeRequest(
            recognizer=f"projects/disco-portal-439405-m4/locations/global/recognizers/_",
            config=types.RecognitionConfig(
                auto_decoding_config=types.AutoDetectDecodingConfig(),
                language_codes=["fr-FR"],
                model="short"
            ),
            content=audio_content,
        )

        app.logger.info(f"📡 Requête envoyée à Google Speech-to-Text.")

        # 🔹 Exécuter la requête
        response = client.recognize(request=request)

        # 🔹 Log détaillé de la réponse complète
        #app.logger.info(f"📩 Réponse brute reçue de Google : {response}")

        # Vérifier si des résultats ont été retournés
        if response.results:
            transcript = response.results[0].alternatives[0].transcript
            app.logger.info(f"✅ Transcription réussie : {transcript}")
            return transcript
        else:
            app.logger.warning(f"⚠️ Google Speech-to-Text n'a retourné aucun résultat.")
            return ""

    except Exception as e:
        app.logger.error(f"🔥 Erreur lors de la transcription avec Google Speech-to-Text : {str(e)}", exc_info=True)
        
        # Vérifier si c'est une erreur d'API spécifique à Google (ex : crédits épuisés)
        if hasattr(e, 'code') and hasattr(e, 'details'):
            app.logger.error(f"🚨 Code d'erreur Google: {e.code} - Détails: {e.details}")

        return ""




def backup_audio_before_delete(file_path, process_id):
    """
    Sauvegarde une copie des fichiers audio enregistrés (ce que l'utilisateur a dit)
    dans recordings/old/{process_id}/ avant suppression.
    """
    if not os.path.exists(file_path):
        app.logger.warning(f"⚠️ Fichier non trouvé pour sauvegarde : {file_path}")
        return

    # 🔹 Création du dossier spécifique au process_id
    old_folder = os.path.join(app.config['UPLOAD_FOLDER'], "old", process_id)
    os.makedirs(old_folder, exist_ok=True)  # ✅ Création récursive si nécessaire

    # 🔹 Générer le chemin cible dans le dossier du process_id
    new_path = os.path.join(old_folder, os.path.basename(file_path))

    try:
        shutil.copy2(file_path, new_path)  # 📂 Copie avec conservation des métadonnées
        app.logger.info(f"📦 Fichier sauvegardé pour {process_id} : {new_path}")
    except Exception as e:
        app.logger.error(f"🔥 Erreur lors de la sauvegarde du fichier avant suppression : {str(e)}")




def record_and_transcribe(
    client_ip,
    client_port,
    process_id,
    stop_event,
    server_port,
    capture_duration=10,
    type_collecte="collecte_id_client",
    silence_seconds=2.5,
    silence_db=-40
):
    """
    Enregistre l'audio utilisateur via RTP et le transcrit en texte.
    Utilise FFmpeg pour détecter le silence et couper l’enregistrement.
    """
    try:
        app.logger.info(f"[{process_id}] 🎙️ Début enregistrement. Max={capture_duration}s | "
                        f"silence={'off' if silence_seconds is None else f'{silence_seconds}s @ {silence_db}dB'} | "
                        f"type_collecte={type_collecte}")

        app.logger.info(f"[{process_id}] 🌐 Port RTP assigné : {server_port}")

        sdp_file_path = f"recordings/{process_id}.sdp"
        audio_file_path = f"recordings/{process_id}.wav"

        generate_sdp_file(server_port, sdp_file_path)

        if os.path.exists(audio_file_path):
            backup_audio_before_delete(audio_file_path, process_id)
            os.remove(audio_file_path)

        af_args = []
        if silence_seconds is not None:
            af_args = ['-af', f"silencedetect=n={silence_db}dB:d={silence_seconds}"]

        receive_command = [
            'ffmpeg', '-nostdin', '-hide_banner', '-loglevel', 'info',
            '-protocol_whitelist', 'file,udp,rtp', '-i', sdp_file_path,
            '-acodec', 'pcm_s16le', '-ar', '8000', '-ac', '1',
            '-af', f"silencedetect=n={silence_db}dB:d={silence_seconds}",
            '-t', str(capture_duration),
            audio_file_path
        ]

        app.logger.info(f"[{process_id}] 🎧 FFmpeg lancé : {' '.join(receive_command)}")

        process = subprocess.Popen(
            receive_command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1
        )

        silence_detected = False
        start_time = time.time()

        # Lecture ligne par ligne en temps réel
        for line in process.stderr:
            if "silence_start" in line:
                app.logger.info(f"[{process_id}] 🤫 Silence détecté — arrêt de l'enregistrement.")
                silence_detected = True
                process.terminate()
                break

        process.wait(timeout=capture_duration + 2)

        # Vérifie si fichier audio généré
        if not os.path.exists(audio_file_path) or os.path.getsize(audio_file_path) == 0:
            app.logger.warning(f"[{process_id}] 📞 L'utilisateur a probablement raccroché prématurément.")
            update_process_history(process_id, "system", "L'utilisateur a raccroché avant la fin de la collecte.")
            update_process_status(process_id, "Termine")
            stop_event.set()
            release_rtp_port(server_port)
            return None

        if silence_detected:
            app.logger.info(f"[{process_id}] ✅ Fin anticipée suite à détection de silence.")
        else:
            elapsed = time.time() - start_time
            app.logger.info(f"[{process_id}] 🕓 Fin après durée max ({elapsed:.1f}s).")

        user_text = speech_to_text_google(audio_file_path)

        if user_text:
            app.logger.info(f"[{process_id}] ✅ Transcription: {user_text}")
            if type_collecte == "collecte_id_client":
                cleaned_text = re.sub(r'\D+', '', user_text)
                app.logger.info(f"[{process_id}] 🔢 Nettoyé (digits): {cleaned_text}")
                update_process_history(process_id, "user", cleaned_text)
                return cleaned_text
            else:
                update_process_history(process_id, "user", user_text)
                return user_text
        else:
            app.logger.warning(f"[{process_id}] ⚠️ Aucune transcription obtenue.")
            return None

    except Exception as e:
        app.logger.error(f"[{process_id}] ❌ Erreur record_and_transcribe : {str(e)}", exc_info=True)
        return None



def transcribe_audio(audio_file):
    client = SpeechClient()
    with open(audio_file, "rb") as audio_file:
        audio_content = base64.b64encode(audio_file.read()).decode("utf-8")
    request = cloud_speech.RecognizeRequest(
        recognizer=f"projects/disco-portal-439405-m4/locations/global/recognizers/_",
        config=types.RecognitionConfig(
            auto_decoding_config=types.AutoDetectDecodingConfig(),
            language_codes=["fr-FR"],
            model="short"
        ),
        content=audio_content,
    )
    response = client.recognize(request=request)
    if response.results:
        return response.results[0].alternatives[0].transcript
    return ""


def is_number(text):
    return bool(re.match(r'^[0-9]+$', text))

def update_dictated_number(process_id, dictated_number):
    """
    Met à jour le champ dictated_number dans la base de données.
    """
    connection = get_mysql_connection()
    if not connection:
        app.logger.error("🚨 Impossible d'obtenir une connexion MySQL pour mettre à jour le numéro dicté.")
        return

    try:
        with connection.cursor() as cur:
            cur.execute("UPDATE process_status SET dictated_number = %s WHERE process_id = %s", (dictated_number, process_id))
            connection.commit()
            app.logger.info(f"✅ Numéro dicté '{dictated_number}' enregistré pour le processus {process_id}.")
    except MySQLdb.OperationalError as e:
        app.logger.error(f"🔥 Erreur lors de l'enregistrement du numéro dicté : {str(e)}")
    finally:
        if connection:
            connection.close()  # 🔹 Fermeture explicite de la connexion




def slow_down_audio(input_file, output_file, speed_factor=0.95):
    """
    Ralentit l'audio en diminuant la vitesse.
    :param input_file: Chemin du fichier d'entrée.
    :param output_file: Chemin du fichier de sortie.
    :param speed_factor: Facteur de vitesse (1.0 = normal, <1.0 = plus lent, >1.0 = plus rapide).
    """
    sound = AudioSegment.from_file(input_file)
    slowed_sound = sound._spawn(sound.raw_data, overrides={
        "frame_rate": int(sound.frame_rate * speed_factor)
    }).set_frame_rate(sound.frame_rate)
    
    slowed_sound.export(output_file, format="wav")
    return output_file  # Retourne le fichier ralenti

def get_collecte_type_from_rules(client_code):
    rules_file = os.path.join(app.config['UPLOAD_FOLDER'], "rules", f"{client_code}.json")
    
    if not os.path.exists(rules_file):
        app.logger.warning(f"[{client_code}] ❌ Fichier de règles non trouvé. Défaut à collecte_id_client.")
        return "collecte_id_client"

    try:
        with open(rules_file, "r") as f:
            rules = json.load(f)

        if "type_collecte" in rules:
            return rules["type_collecte"]

        if "intention" in rules:  # 🔹 ajout pour activer intention
            return "collecte_intention"

        if "min" in rules and "max" in rules:
            return "collecte_id_client"

        return "collecte_identite"

    except Exception as e:
        app.logger.error(f"🔥 Erreur lecture fichier de règles {client_code}.json : {e}")
        return "collecte_id_client"



def load_client_rules(client_code):
    rules_file = os.path.join(app.config['UPLOAD_FOLDER'], "rules", f"{client_code}.json")
    if not os.path.exists(rules_file):
        app.logger.warning(f"Aucune règle trouvée pour le client {client_code}. Règles par défaut appliquées.")
        return {"min": 200000, "max": 2000000, "min_digits": 6}
    with open(rules_file, "r") as f:
        return json.load(f)

def process_rtp_stream(process_id, client_ip, client_port, server_port, stop_event, client_code):
    try:
        app.logger.info(f"🎙 Démarrage du traitement RTP pour {process_id} - Client: {client_ip}:{client_port}")

        # 🔧 Chargement des règles personnalisées du client
        rules = load_client_rules(client_code)

        # Utilisation des audios personnalisés du client
        client_audio_files = get_audio_paths_for_client(client_code)
        welcome_audio = client_audio_files["welcome"]
        inject_audio_to_rtp(welcome_audio, client_ip, client_port, process_id)
        update_process_history(process_id, "operator", "Audio de bienvenue envoyé")

        attempts = 0
        max_attempts = 2
        user_text = ''
        digit_count = 0

        while attempts < max_attempts and not stop_event.is_set():
            attempts += 1
            capture_duration = 10 if attempts == 1 else 15
            app.logger.info(f"[{process_id}] 🏁 Tentative {attempts} d'enregistrement via RTP.")

            user_text = record_and_transcribe(client_ip, client_port, process_id, stop_event, server_port,capture_duration,"collecte_id_client")

            digit_count = sum(c.isdigit() for c in user_text) if user_text else 0
            number_match = re.findall(r'\d+', user_text) if user_text else []
            number_int = int(''.join(number_match)) if number_match else 0

            app.logger.info(f"[{process_id}] 🧠 Règles : min_digits={rules['min_digits']}, min={rules['min']}, max={rules['max']}")
            app.logger.info(f"[{process_id}] 🧾 Interprétation : digits={digit_count}, number={number_int}")

            if digit_count >= rules["min_digits"] and rules["min"] <= number_int <= rules["max"]:
                transfer_audio = client_audio_files["transfer"]
                inject_audio_to_rtp(transfer_audio, client_ip, client_port, process_id)
                update_process_history(process_id, "operator", "Confirmation audio préenregistrée envoyée")

                update_dictated_number(process_id, user_text)
                update_process_status(process_id, "Termine")
                stop_event.set()
                release_rtp_port(server_port)
                return

            elif digit_count >= 2 and attempts < max_attempts:
                retry_audio = client_audio_files["retry_fast"]
                inject_audio_to_rtp(retry_audio, client_ip, client_port, process_id)
                update_process_history(process_id, "operator", "Audio préenregistré de répétition rapide envoyé")

            elif attempts < max_attempts:
                retry_audio = client_audio_files["retry_slow"]
                inject_audio_to_rtp(retry_audio, client_ip, client_port, process_id)
                update_process_history(process_id, "operator", "Audio préenregistré de répétition lente envoyé")

        # Dernier recours : transfert vers opérateur
        transfer_audio = client_audio_files["transfer"]
        inject_audio_to_rtp(transfer_audio, client_ip, client_port, process_id)
        update_process_history(process_id, "operator", "Audio préenregistré de transfert envoyé")

        update_dictated_number(process_id, user_text)
        update_process_status(process_id, "Termine")
        stop_event.set()
        release_rtp_port(server_port)

    except Exception as e:
        app.logger.error(f"🔥 Erreur critique dans process_rtp_stream [{process_id}] : {str(e)}", exc_info=True)

def process_identity_stream(process_id, client_ip, client_port, server_port, stop_event, client_code):
    try:
        app.logger.info(f"🎙 Démarrage de la collecte d'identité pour {process_id} - Client: {client_ip}:{client_port}")

        client_audio_files = get_audio_paths_for_client(client_code)
        welcome_audio = client_audio_files["welcome"]
        inject_audio_to_rtp(welcome_audio, client_ip, client_port, process_id)
        update_process_history(process_id, "operator", "Demande nom et prénom")

        attempts = 0
        max_attempts = 2
        full_text = ''
        nom, prenom = None, None
        matched = False

        while attempts < max_attempts and not stop_event.is_set():
            attempts += 1
            capture_duration = 10 if attempts == 1 else 15
            app.logger.info(f"[{process_id}] 🏁 Tentative {attempts} d'enregistrement nom/prénom via RTP.")

            full_text = record_and_transcribe(client_ip, client_port, process_id, stop_event, server_port, capture_duration, "collecte_identite")
            update_process_history(process_id, "user", full_text or "[inconnu]")

            if full_text:
                words = full_text.strip().split()
                if len(words) >= 2:
                    prenom = words[0]
                    nom = ' '.join(words[1:])
                    app.logger.info(f"[{process_id}] 🧠 Tentative d'interprétation : prénom = {prenom}, nom = {nom}")

                    match = find_matching_client(nom, prenom, client_code)
                    if match and "nom_detecte" not in match:
                        nom = match.get("Client_Nom",nom)
                        prenom=match.get("Client_Prénom",prenom)
                        inject_audio_to_rtp(client_audio_files["transfer"], client_ip, client_port, process_id)
                        update_process_history(process_id, "operator", f"Correspondance trouvée : {prenom} {nom}")
                        update_process_status(process_id, "Termine")

                        numero = match.get("Client_Code", None)

                        connection = get_mysql_connection()
                        if connection:
                            try:
                                with connection.cursor() as cur:
                                    cur.execute(
                                        "UPDATE process_status SET nom=%s, prenom=%s, dictated_number=%s WHERE process_id=%s",
                                        (nom, prenom, numero, process_id)
                                    )
                                    connection.commit()
                                    app.logger.info(f"[{process_id}] 🔁 Données mises à jour (nom, prénom, numéro): {prenom} {nom} - {numero}")
                            finally:
                                connection.close()
                        matched = True
                        stop_event.set()
                        release_rtp_port(server_port)
                        return
                    else:
                        app.logger.info(f"[{process_id}] ❌ Aucune correspondance trouvée mais nom/prénom détectés : {prenom} {nom}")
                        update_process_history(process_id, "operator", f"Nom détecté : {prenom}, Prénom détecté : {nom}")
                else:
                    app.logger.warning(f"[{process_id}] ❌ Moins de 2 mots détectés dans le texte : {full_text}")
            else:
                app.logger.warning(f"[{process_id}] ❌ Aucune transcription obtenue lors de la tentative {attempts}")

            # ❌ Re-demande uniquement si pas de match
            if not matched and attempts < max_attempts:
                retry_audio = client_audio_files["retry_fast"] if attempts == 1 else client_audio_files["retry_slow"]
                inject_audio_to_rtp(retry_audio, client_ip, client_port, process_id)
                update_process_history(process_id, "operator", f"Re-demande prénom/nom (tentative {attempts})")

        # 🔚 Aucune correspondance après toutes les tentatives
        # if not matched:
        #     if nom and prenom:
        #         connection = get_mysql_connection()
        #         if connection:
        #             try:
        #                 with connection.cursor() as cur:
        #                     cur.execute(
        #                         "UPDATE process_status SET nom=%s, prenom=%s WHERE process_id=%s",
        #                         (nom, prenom, process_id)
        #                     )
        #                     connection.commit()
        #                     app.logger.info(f"[{process_id}] 💾 Nom et prénom sauvegardés malgré l'absence de correspondance : {prenom} {nom}")
        #             finally:
        #                 connection.close()

        #     inject_audio_to_rtp(client_audio_files["transfer"], client_ip, client_port, process_id)
        #     update_process_history(process_id, "operator", "Aucune correspondance. Transfert vers opérateur.")
        #     update_process_status(process_id, "Termine")
        #     stop_event.set()

        # 🔚 Dernière tentative : on envoie à l'assistant OpenAI pour tentative finale
        if not matched and full_text:
            try:
                # 🗣️ Demande avec bip
                prompt_audio = text_to_speech_with_beep(
                    "Pouvez-vous épeler votre nom et prénom, ou donner un indicatif ?"
                )
                if prompt_audio:
                    inject_audio_to_rtp(
                        os.path.join(app.config['UPLOAD_FOLDER'], prompt_audio),
                        client_ip, client_port, process_id
                    )
                    update_process_history(process_id, "operator", "Demande d'épellation envoyée")

                # 🎤 Enregistrement de l'épellation sur 40s
                spelling_text = record_and_transcribe(
                    client_ip, client_port, process_id,
                    stop_event,
                    server_port,
                    capture_duration=75,          # up from 40s
                    type_collecte="collecte_identite",
                    silence_seconds=4.5,          # up from 2.5s
                    stt_model="long"              # better for long utterances
                )
                update_process_history(process_id, "user", spelling_text or "[inconnu]")

                if not spelling_text:
                    app.logger.warning(f"[{process_id}] ❌ Aucun texte dicté par l'utilisateur (fallback sur full_text).")
                    spelling_text = full_text  # fallback minimaliste

                # 🧵 Construit le contexte avec l'historique complet
                history_for_llm = format_history_for_llm(process_id, max_items=30)

                # 🤖 Envoi à OpenAI avec contexte + épellation
                app.logger.info(f"[{process_id}] 🤖 Envoi à l'assistant avec historique + épellation.")
                app.logger.info(f"[{process_id}] 🔎 Historique envoyé:\n{history_for_llm}")
                app.logger.info(f"[{process_id}] 🔎 Épellation envoyée: {spelling_text}")

                result = ask_identity_assistant(
                    transcribed_text=spelling_text,
                    assistant_id=OPENAI_ASSISTANT_ID,
                    context_text=history_for_llm
                )
                app.logger.info(f"[{process_id}] 🧠 Résultat OpenAI : {json.dumps(result, ensure_ascii=False)}")

                nom = result.get("nom")
                prenom = result.get("prenom")
                numero = result.get("numero")

                if not nom or not prenom:
                    raise ValueError("Assistant n'a pas retourné de nom/prénom.")

                inject_audio_to_rtp(client_audio_files["transfer"], client_ip, client_port, process_id)
                update_process_history(process_id, "operator", f"Correspondance via assistant : {prenom} {nom}")
                update_process_status(process_id, "Termine")

                connection = get_mysql_connection()
                if connection:
                    try:
                        with connection.cursor() as cur:
                            cur.execute(
                                "UPDATE process_status SET nom=%s, prenom=%s, dictated_number=%s WHERE process_id=%s",
                                (nom, prenom, numero, process_id)
                            )
                            connection.commit()
                            app.logger.info(f"[{process_id}] 💾 Résultat assistant sauvegardé : {prenom} {nom} ({numero})")
                    finally:
                        connection.close()

                stop_event.set()
                release_rtp_port(server_port)
                return

            except Exception as e:
                app.logger.error(f"[{process_id}] ❌ Erreur lors de l’appel à l’assistant OpenAI : {str(e)}")

        # 🔁 Si tout échoue malgré la relance OpenAI : transfert opérateur
        inject_audio_to_rtp(client_audio_files["transfer"], client_ip, client_port, process_id)
        update_process_history(process_id, "operator", "Aucune correspondance. Transfert vers opérateur.")
        update_process_status(process_id, "Termine")
        stop_event.set()
        release_rtp_port(server_port)



        

    except Exception as e:
        app.logger.error(f"🔥 Erreur dans process_identity_stream [{process_id}] : {str(e)}", exc_info=True)



def update_process_status(process_id, status):
    """
    Met à jour le statut du processus dans la base de données.
    """
    connection = get_mysql_connection()
    if not connection:
        return

    try:
        cur = connection.cursor()
        cur.execute("UPDATE process_status SET status = %s WHERE process_id = %s", (status, process_id))
        connection.commit()
        cur.close()
        connection.close()
        app.logger.info(f"✅ Process {process_id} status updated to {status}")
    except Exception as e:
        app.logger.error(f"🔥 Erreur MySQL lors de la mise à jour du statut : {str(e)}")

port_lock = threading.Lock()
available_ports = set(range(RTP_PORT_MIN, RTP_PORT_MAX + 1))

def generate_unique_port(client_code=None):
    """
    Génère un port RTP aléatoire et thread-safe.
    Évite les collisions même avec plusieurs appels simultanés.
    """
    try:
        default_min, default_max = RTP_PORT_MIN, RTP_PORT_MAX
        rtp_min, rtp_max = default_min, default_max

        # Lecture éventuelle des règles client
        if client_code:
            rules_path = os.path.join(app.config['UPLOAD_FOLDER'], "rules", f"{client_code}.json")
            if os.path.exists(rules_path):
                try:
                    with open(rules_path, "r") as f:
                        rules = json.load(f)
                    rtp_min = int(rules.get("rtp_port_min", default_min))
                    rtp_max = int(rules.get("rtp_port_max", default_max))
                except Exception as e:
                    app.logger.warning(f"[{client_code}] ⚠️ Lecture des règles RTP échouée : {e}")

        # 🔒 section critique : on choisit et retire le port dans le lock
        global available_ports
        with port_lock:
            valid_ports = [p for p in available_ports if rtp_min <= p <= rtp_max]
            if not valid_ports:
                raise RuntimeError(f"Aucun port RTP disponible dans {rtp_min}-{rtp_max}")

            port = random.choice(valid_ports)
            available_ports.remove(port)
            app.logger.info(f"🎧 Port RTP {port} réservé pour {client_code or 'global'} (plage {rtp_min}-{rtp_max})")
            return port

    except Exception as e:
        app.logger.error(f"🔥 Erreur generate_unique_port({client_code}): {e}", exc_info=True)
        raise

def release_rtp_port(port):
    """
    Libère un port RTP réservé.
    """
    global available_ports
    with port_lock:
        if RTP_PORT_MIN <= port <= RTP_PORT_MAX:
            available_ports.add(port)
            app.logger.info(f"🔓 Port RTP {port} libéré.")




def get_mysql_connection():
    """ Vérifie la connexion MySQL avec les paramètres d’environnement """
    mysql_host = os.getenv('MYSQL_HOST', 'localhost')  # Défini dans le docker-compose
    mysql_user = os.getenv('MYSQL_USER', 'root')
    mysql_password = os.getenv('MYSQL_PASSWORD', 'lbeina')
    mysql_db = os.getenv('MYSQL_DB', 'audio_processing_db')
    mysql_port = int(os.getenv('MYSQL_PORT', 3306))


    try:
        connection = MySQLdb.connect(
            host=mysql_host,
            user=mysql_user,
            passwd=mysql_password,
            db=mysql_db,
            port=mysql_port,
            connect_timeout=10
        )
        app.logger.debug(f"Connexion MySQL -> {mysql_host}:{mysql_port}/{mysql_db}")

        return connection
    except MySQLdb.OperationalError as e:
        print(f"🚨 Impossible de se connecter à MySQL ({mysql_host}:{mysql_port}) : {e}")
        return None


if not get_mysql_connection():
    app.logger.critical("🚨 Échec de la connexion MySQL au démarrage de l'application. Vérifiez les logs.")




def generate_beep(filename="beep.wav", duration_ms=500, frequency=1000):
    """
    Génère un signal sonore sonore de la durée et fréquence spécifiées.
    """
    beep = Sine(frequency).to_audio_segment(duration=duration_ms)
    beep.export(filename, format="wav")
    return filename

# Exemple : Générer un signal sonore de 500 ms à 1000 Hz
generate_beep("recordings/beep.wav")

def text_to_speech_with_beep(text, filename="response.wav"):
    try:
        app.logger.info(f"🗣 Début de la conversion du texte en audio avec BEEP. Texte : {text}")

        # Conversion en audio avec gTTS
        tts = gTTS(text=text, lang='fr')
        temp_mp3 = os.path.join(app.config['UPLOAD_FOLDER'], 'temp.mp3')
        tts.save(temp_mp3)

        if not os.path.exists(temp_mp3):
            app.logger.error(f"❌ Le fichier MP3 n'a pas été créé : {temp_mp3}")
            return None

        # Charger le fichier MP3
        sound = AudioSegment.from_mp3(temp_mp3)
        beep = AudioSegment.from_wav(os.path.join(app.config['UPLOAD_FOLDER'], "beep.wav"))  # Charger le signal sonore

        # Ajouter 2 secondes de silence avant le message
        silence_segment = AudioSegment.silent(duration=2000)
        sound_with_silence = silence_segment + sound

        # Ajouter le signal sonore après le message
        final_sound = sound_with_silence + beep

        # Exportation du fichier avant ralentissement
        temp_wav = os.path.join(app.config['UPLOAD_FOLDER'], filename)
        final_sound.export(temp_wav, format="wav")

        # Appliquer le ralentissement du son
        slowed_wav = f"slow_{filename}"  # ✅ Nom final du fichier ralenti (sans chemin)
        slowed_wav_path = os.path.join(app.config['UPLOAD_FOLDER'], slowed_wav)  # ✅ Chemin complet
        slow_down_audio(temp_wav, slowed_wav_path, speed_factor=0.95)  # ✅ Ralentir l'audio


        # Nettoyage des fichiers temporaires
        os.remove(temp_mp3)
        os.remove(temp_wav)

        app.logger.info(f"✅ Conversion texte en audio terminée avec signal sonore et ralentissement. Fichier généré : {slowed_wav}")
        return slowed_wav

    except Exception as e:
        app.logger.error(f"🔥 Erreur lors de la conversion texte en audio avec signal sonore : {str(e)}")
        return None



def process_already_running(client_ip, client_port):
    """
    Vérifie si un processus avec la même IP et port est déjà en cours.
    """
    connection = get_mysql_connection()
    if not connection:
        app.logger.error("🚨 Impossible d'obtenir une connexion MySQL")
        return False

    try:
        with connection.cursor() as cur:
            query = """
            SELECT COUNT(*) FROM process_status
            WHERE client_ip = %s AND client_port = %s AND status = 'En cours'
            """
            cur.execute(query, (client_ip, client_port))
            result = cur.fetchone()
            return result and result[0] > 0
    except MySQLdb.OperationalError as e:
        app.logger.error(f"❌ Erreur MySQL lors de la requête : {str(e)}")
        return False
    finally:
        connection.close()

def add_process_to_db(process_id, client_ip, client_port, server_port, status):
    """
    Ajoute un processus dans la base de données avec son état initial.
    """
    connection = get_mysql_connection()
    if not connection:
        app.logger.error("🚨 Impossible d'obtenir une connexion MySQL pour insérer un processus.")
        return

    try:
        with connection.cursor() as cur:
            query = """
            INSERT INTO process_status (process_id, client_ip, client_port, server_port, status, history)
            VALUES (%s, %s, %s, %s, %s, %s)
            """
            empty_history = json.dumps([])  # ✅ Initialiser avec une liste vide pour éviter NULL
            cur.execute(query, (process_id, client_ip, client_port, server_port, status, empty_history))
            connection.commit()
            app.logger.info(f"✅ Process {process_id} ajouté à la base avec statut {status}.")
    except MySQLdb.OperationalError as e:
        app.logger.error(f"🔥 Erreur MySQL lors de l'ajout du processus {process_id} : {str(e)}")
    finally:
        connection.close()



def normalize(text):
    # Supprime les accents, met en majuscules, enlève ponctuation
    text = unicodedata.normalize('NFKD', text).encode('ASCII', 'ignore').decode()
    return re.sub(r"[^\w\s]", '', text).upper().strip()


def normalize(text):
    return str(text).strip().lower().replace("-", " ").replace("_", " ")



def parse_json_response(raw_text, process_id=None):
    cleaned = raw_text.strip()

    # Nettoyer bloc markdown éventuel
    if cleaned.startswith("```json"):
        cleaned = cleaned.replace("```json", "").replace("```", "").strip()
    elif cleaned.startswith("```"):
        cleaned = cleaned.replace("```", "").strip()

    try:
        return json.loads(cleaned)
    except json.JSONDecodeError as e:
        if process_id:
            app.logger.error(f"[{process_id}] ❌ Erreur de parsing JSON : {str(e)}")
        return {
            "prenom": None,
            "nom": None
        }


def find_matching_client(nom, prenom, client_code):
    xlsx_path = os.path.join(app.config['UPLOAD_FOLDER'], "rules", client_code, "data.xlsx")

    if not os.path.exists(xlsx_path):
        app.logger.error(f"❌ Fichier Excel introuvable pour la campagne {client_code} : {xlsx_path}")
        return None

    try:
        df = pd.read_excel(xlsx_path, dtype=str).fillna('')
        nom_input = normalize(nom)
        prenom_input = normalize(prenom)
        input_combined = f"{prenom_input} {nom_input}"

        # Créer la liste de noms complets
        names_map = df.apply(lambda row: f"{normalize(row['Client_Prénom'])} {normalize(row['Client_Nom'])}", axis=1).tolist()

        best_match_str, best_score, match_index = process.extractOne(
            input_combined, names_map, scorer=fuzz.token_sort_ratio
        )

        if best_score >= 80:
            matched_row = df.iloc[match_index]
            app.logger.info(f"✅ Match flou ({best_score}%) trouvé pour \"{prenom} {nom}\" ➤ {best_match_str}")
            return matched_row.to_dict()

        app.logger.warning(f"❌ Aucun match suffisant (score={best_score}%) pour \"{prenom} {nom}\"")
        return {"nom_detecte": nom, "prenom_detecte": prenom}

    except Exception as e:
        app.logger.error(f"🔥 Erreur lors du matching : {e}")
        return {"nom_detecte": nom, "prenom_detecte": prenom}



def get_process_from_db(process_id):
    try:
        connection = get_mysql_connection()
        cur = connection.cursor(MySQLdb.cursors.DictCursor)
        query = "SELECT process_id, status, dictated_number, history, nom, prenom FROM process_status WHERE process_id = %s"
        cur.execute(query, (process_id,))
        result = cur.fetchone()
        cur.close()
        connection.close()

        if result:
            # Désérialiser history en liste JSON
            if result.get("history"):
                try:
                    result["history"] = json.loads(result["history"])
                except json.JSONDecodeError:
                    result["history"] = []

        return result
    except Exception as e:
        app.logger.error(f"Erreur lors de la récupération du processus {process_id} : {str(e)}")
        return None



@ns_maya.route('/start')
class MayaStart(Resource):
    @ns_maya.expect(maya_start_model, validate=True)
    @ns_maya.response(200, 'Process started successfully', start_response_model)
    @ns_maya.response(409, 'Conflict: Process already running with the same port', error_response_model)
    @ns_maya.response(500, 'Unexpected Error', error_response_model)

    def post(self):
        try:
            data = request.json
            app.logger.info(f"📥 Requête reçue : {json.dumps(data)}")

            process_id = str(uuid.uuid4())
            client_ip = data['rtp'].get('address', None)
            client_port = data['rtp'].get('port', None)
            client_code = data.get('campaignName', 'provence') 

            if not client_ip or not client_port:
                app.logger.error(f"⛔️ Adresse IP ou port non définis ! Données reçues : {data}")
                return jsonify({"message": "Invalid request, missing IP or port"}), 400

            app.logger.info(f"🔍 Vérification de l'existence d'un processus en cours pour {client_ip}:{client_port}")

            # Vérifier si un processus avec la même IP et le même port client est déjà en cours
            if process_already_running(client_ip, client_port):
                app.logger.warning(f"⚠️ Processus déjà en cours pour IP {client_ip} et port {client_port}")
                response = {"message": "Process already running with the same IP and port"}
                return app.response_class(
                    response=json.dumps(response),
                    status=409,
                    mimetype='application/json'
                )


            
            process_id = f"{client_code}_{uuid.uuid4()}"
            #server_port = int(os.environ.get("RTP_PORT", 5004))  # 5004 par défaut si non défini
            server_port = generate_unique_port(client_code)

            app.logger.info(f"🆕 Nouveau processus créé : {process_id}, serveur RTP : {server_port}")

            # Ajouter le processus dans la base de données
            add_process_to_db(process_id, client_ip, client_port, server_port, 'En cours')
            app.logger.info(f"✅ Process ajouté à la base : {process_id}")

            # Lancement du thread RTP
            stop_event = Event()
            type_collecte = get_collecte_type_from_rules(client_code)
            app.logger.info(f"[{process_id}] 📌 Type de collecte détecté pour {client_code} : {type_collecte}")

            if type_collecte == "collecte_identite":
                rtp_thread = Thread(
                    target=process_identity_stream,
                    args=(process_id, client_ip, client_port, server_port, stop_event, client_code)
                )
            elif type_collecte == "collecte_intention":
                rtp_thread = Thread(
                    target=process_intention_stream,
                    args=(process_id, client_ip, client_port, server_port, stop_event, client_code)
                )
            else:
                rtp_thread = Thread(
                    target=process_rtp_stream,
                    args=(process_id, client_ip, client_port, server_port, stop_event, client_code)
                )

            rtp_thread.start()
            app.logger.info(f"🚀 Thread RTP lancé pour le process {process_id} (type_collecte={type_collecte})")

            with process_lock:
                process_threads[process_id] = (stop_event, rtp_thread)

            response = {
                "processId": process_id,
                "rtp": {
                    "port": server_port,
                    "address": SERVER_IP  # ⚠️ Vérifie bien que SERVER_IP est défini !
                }
            }

            try:
                json_response = json.dumps(response)  # Vérification avant l'envoi
                app.logger.info(f"📤 Réponse prête à être envoyée : {json_response}")
                return app.response_class(
                    response=json_response,
                    status=200,
                    mimetype='application/json'
                )
            except Exception as e:
                app.logger.error(f"❌ Erreur de sérialisation JSON : {e}")
                return jsonify({"error": "Internal Server Error"}), 500



        except Exception as e:
            app.logger.error(f"🔥 Exception dans POST /api/start : {str(e)}", exc_info=True)
            return jsonify({"message": "Unexpected Error occurred", "error": str(e)}), 500


@ns_maya.route('/processes')
class MayaProcesses(Resource):
    def get(self):
        """
        Récupère la liste des processus en cours.
        """
        connection = get_mysql_connection()
        if not connection:
            return jsonify({"message": "Erreur de connexion à la base de données"}), 500

        try:
            with connection.cursor(MySQLdb.cursors.DictCursor) as cur:
                cur.execute("SELECT process_id, status, dictated_number FROM process_status WHERE status != 'Supprime'")
                processes = cur.fetchall()
                return jsonify(processes)
        except Exception as e:
            app.logger.error(f"🔥 Erreur lors de la récupération des processus : {str(e)}", exc_info=True)
            return jsonify({"message": "Erreur interne"}), 500
        finally:
            connection.close()  # ✅ Fermeture de la connexion pour éviter les fuites de connexion

@ns_maya.route('/process/<string:processId>', methods=['GET', 'DELETE'])
class MayaProcess(Resource):

    @ns_maya.response(200, 'Process status', process_response_model)
    @ns_maya.response(204, 'Process not found, returning no content')
    @ns_maya.response(500, 'Internal server error', error_response_model)

    def get(self, processId):
        try:
            process = get_process_from_db(processId)

            if not process:
                return '', 204  # Process non trouvé

            historique = process.get('history', [])
            if isinstance(historique, str):
                try:
                    historique = json.loads(historique)
                except json.JSONDecodeError:
                    historique = []

            # Extraire uniquement les messages utilisateur
            transcription = ", ".join(
                f"{entry['role']}: {entry['message']}" for entry in historique if 'role' in entry and 'message' in entry
            )

            # ✅ Nettoyage du process_id
            raw_process_id = process.get('process_id', '')
            clean_process_id = raw_process_id.split('_')[-1] if '_' in raw_process_id else raw_process_id

            response = {
                "done": str(process.get('status', '')).strip().lower() == "termine",
                "data": {
                    "process_id": clean_process_id,
                    "status": process.get('status'),
                    "numero": process.get('dictated_number'),
                    "transcription": transcription,
                    "nom": process.get('nom'),
                    "prenom": process.get('prenom'),
                    # "intention": {
                    #     "categorie": process.get('intention_categorie'),
                    #     "sous": process.get('intention_sous'),
                    #     "resume": process.get('intention_resume')
                    # }
                }
            }

            # ✅ Si le process est terminé, log complet du JSON propre
            status_clean = str(process.get('status', '')).strip().lower()
            if status_clean == "termine":
                pretty_json = json.dumps(response, indent=2, ensure_ascii=False)
                app.logger.info(f"📤 Réponse complète envoyée pour process {processId} (status=Termine):\n{pretty_json}")

            return app.response_class(
                response=json.dumps(response),
                status=200,
                mimetype='application/json'
            )

        except Exception as e:
            app.logger.error(f"🔥 Erreur lors de la récupération du processus {processId}: {str(e)}", exc_info=True)
            return jsonify({"message": "Erreur interne"}), 500




    def delete(self, processId):
        """
        Supprime un processus en cours.
        """
        with process_lock:
            if processId in process_threads:  
                stop_event, thread = process_threads.pop(processId)
                stop_event.set()
                thread.join()

        connection = get_mysql_connection()
        if not connection:
            return jsonify({"message": "Erreur de connexion à la base de données"}), 500

        try:
            with connection.cursor() as cur:
                #cur.execute("DELETE FROM process_status WHERE process_id = %s", (processId,))  
                cur.execute("UPDATE process_status SET status = 'Supprime' WHERE process_id = %s", (processId,))
                connection.commit()
            return jsonify({"message": "Process deleted"})
        except Exception as e:
            app.logger.error(f"🔥 Erreur lors de la suppression du processus {processId}: {str(e)}", exc_info=True)
            return jsonify({"message": "Erreur interne"}), 500
        finally:
            connection.close()  # ✅ Fermeture de la connexion pour éviter les fuites

if __name__ == '__main__':
    app.run(debug=True, host='0.0.0.0', port=int(os.environ.get("PORT", 4900)))


