from gtts import gTTS
from pydub import AudioSegment
from pydub.generators import Sine
import os
import subprocess

# Chemin où seront placés les fichiers audio préenregistrés
output_folder = "recordings/prerecorded/provence"
os.makedirs(output_folder, exist_ok=True)

# Définition des nouveaux textes à convertir
texts = {
    "welcome": "Bonjour, nous allons vous passer un conseiller. Avant cela, pour vous identifier, merci de nous donner votre nom et prénom après le signal sonore.",
    "transfer": "Merci de rester en ligne et patienter, un opérateur va prendre votre demande.",
    "retry_fast": "Je n’ai pas bien compris. Pouvez-vous répéter votre nom et prénom après le signal sonore ?",
    "retry_slow": "Toujours rien détecté. Merci de dire clairement votre nom et prénom après le signal sonore."
}


# Fonction pour générer un beep sonore
def generate_beep(duration_ms=500, frequency=1000):
    beep = Sine(frequency).to_audio_segment(duration=duration_ms)
    return beep.set_frame_rate(8000).set_channels(1).set_sample_width(2)

# Fonction pour créer un fichier audio final (TTS + beep facultatif)
def create_audio_file(text, filename, add_beep=False):
    temp_mp3 = "temp.mp3"
    temp_wav = "temp.wav"

    # Générer le TTS (français)
    tts = gTTS(text=text, lang='fr')
    tts.save(temp_mp3)

    # Charger le fichier MP3 avec pydub
    audio = AudioSegment.from_mp3(temp_mp3)

    # Ajouter 2 secondes de silence au début
    silence = AudioSegment.silent(duration=2000)
    final_audio = silence + audio

    # Ajouter le beep à la fin si nécessaire
    if add_beep:
        beep = generate_beep()
        final_audio += beep

    # Exporter en WAV intermédiaire
    final_audio.export(temp_wav, format="wav")

    # Convertir en PCM alaw, 8000Hz, mono via FFmpeg
    final_output = os.path.join(output_folder, filename)
    subprocess.run([
        'ffmpeg', '-y', '-i', temp_wav,
        '-acodec', 'pcm_alaw', '-ar', '8000', '-ac', '1', final_output
    ], check=True)

    # Nettoyer les fichiers temporaires
    os.remove(temp_mp3)
    os.remove(temp_wav)

    print(f"✅ Fichier créé : {final_output}")

# Génération des fichiers audio requis
create_audio_file(texts["welcome"], "welcome.wav", add_beep=True)
create_audio_file(texts["transfer"], "transfer.wav")
create_audio_file(texts["retry_fast"], "retry_fast.wav", add_beep=True)
create_audio_file(texts["retry_slow"], "retry_slow.wav", add_beep=True)
