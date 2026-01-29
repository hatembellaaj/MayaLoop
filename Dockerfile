# --- Étape 0 : Image de base Python ---
FROM python:3.9-slim

# --- Étape 1 : Créer un utilisateur non-root ---
RUN useradd -m flaskuser

# --- Étape 2 : Définir le répertoire de travail ---
WORKDIR /app

# --- Étape 2.5 : Réparer le problème des signatures GPG Debian (nov 2025) ---
RUN set -eux; \
    echo 'Acquire::AllowInsecureRepositories "true";' > /etc/apt/apt.conf.d/99allow-insecure; \
    echo 'APT::Get::AllowUnauthenticated "true";' > /etc/apt/apt.conf.d/99allow-unauth; \
    apt-get update || true; \
    apt-get install -y --allow-unauthenticated --no-install-recommends \
        ca-certificates \
        wget \
        curl \
        gnupg; \
    mkdir -p /etc/apt/keyrings; \
    wget -qO - https://ftp-master.debian.org/keys/archive-key-13.asc | gpg --dearmor -o /etc/apt/keyrings/debian-archive-keyring.gpg; \
    wget -qO - https://ftp-master.debian.org/keys/archive-key-12.asc | gpg --dearmor -o /etc/apt/keyrings/debian-archive-keyring-12.gpg; \
    apt-get update || true



# --- Étape 3 : Installer les dépendances système ---
RUN apt-get update && apt-get install -y \
    ffmpeg \
    gstreamer1.0-tools \
    gstreamer1.0-plugins-base \
    gstreamer1.0-plugins-good \
    gstreamer1.0-plugins-ugly \
    gstreamer1.0-plugins-bad \
    pkg-config \
    libcairo2-dev \
    libgirepository1.0-dev \
    build-essential \
    default-mysql-client \
    libmariadb-dev-compat \
    curl \
    wget \
    git \
    vim \
    netcat-openbsd \
    python3-dev \
    gnupg \
    && rm -rf /var/lib/apt/lists/* && apt-get clean

# --- Étape 4 : Copier requirements.txt avant le reste ---
COPY requirements.txt .

# --- Étape 5 : Installer les dépendances Python ---
RUN pip install --no-cache-dir -r requirements.txt

# --- Étape 6 : Copier les fichiers de l’application ---
COPY . /app
#COPY .env /app/.env
COPY disco-portal-439405-m4-41809b23a336.json /app/project_credentials.json
COPY recordings/prerecorded /app/recordings/prerecorded

# --- Étape 7 : Variables d'environnement ---
ARG PORT=5000
# 🔁 Nouvelle plage dynamique RTP
ARG RTP_PORT_MIN=5020
ARG RTP_PORT_MAX=5200
ARG FLASK_ENV=dev

ENV FLASK_APP=app.py
ENV FLASK_ENV=${FLASK_ENV}
ENV DATABASE_URL=mysql://root:lbeina@mysql/audio_processing_db
ENV GOOGLE_APPLICATION_CREDENTIALS=/app/project_credentials.json
ENV PORT=${PORT}
ENV RTP_PORT_MIN=${RTP_PORT_MIN}
ENV RTP_PORT_MAX=${RTP_PORT_MAX}
ENV HOST=0.0.0.0

# --- Étape 8 : Exposer les ports ---
EXPOSE ${PORT}
# 🔁 Expose toute la plage RTP utile
EXPOSE 5020-5200/udp

# --- Étape 9 : Préparer les dossiers et droits ---
RUN mkdir -p /app/logs /app/recordings && \
    chmod -R 777 /app/logs /app/recordings && \
    chown -R flaskuser:flaskuser /app

USER flaskuser

# --- Étape 10 : Healthcheck ---
HEALTHCHECK CMD curl -f http://localhost:${PORT:-4900}/health || exit 1

# --- Étape 11 : Lancer Gunicorn ---
CMD ["sh", "-c", "gunicorn --chdir /app --bind 0.0.0.0:$PORT app:app --workers 3 --timeout 120 --log-level info --access-logfile /dev/null --error-logfile -"]