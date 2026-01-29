import os
import json
import hashlib
from pathlib import Path
from pptx import Presentation
from PyPDF2 import PdfReader

INPUT_DIR = "./data"  # ton dossier de fichiers
OUTPUT_FILE = "intents.json"
CHUNK_SIZE = 500
OVERLAP = 50

def chunk_text(text, chunk_size=CHUNK_SIZE, overlap=OVERLAP):
    chunks, start = [], 0
    while start < len(text):
        end = start + chunk_size
        chunks.append(text[start:end])
        start = end - overlap
    return [c.strip() for c in chunks if len(c.strip()) > 50]

def hash_id(content):
    return hashlib.md5(content.encode("utf-8")).hexdigest()[:12]

def extract_text_pdf(file_path):
    reader = PdfReader(file_path)
    return "\n".join(page.extract_text() or "" for page in reader.pages)

def extract_text_pptx(file_path):
    prs = Presentation(file_path)
    texts = []
    for slide in prs.slides:
        for shape in slide.shapes:
            if hasattr(shape, "text"):
                texts.append(shape.text)
    return "\n".join(texts)

def file_to_chunks(file_path):
    if file_path.suffix.lower() == ".pdf":
        text = extract_text_pdf(file_path)
    elif file_path.suffix.lower() == ".pptx":
        text = extract_text_pptx(file_path)
    else:
        return []

    chunks = chunk_text(text)
    entries = []
    for i, chunk in enumerate(chunks):
        content_id = f"{file_path.stem}_{i}_{hash_id(chunk)}"
        entries.append({
            "id": content_id,
            "categorie": None,
            "sous_intention": None,
            "resume": chunk[:80] + "...",
            "source": str(file_path.name),
            "content": chunk
        })
    return entries

def add_manual_examples():
    examples = [
        {"categorie":"admin","sous_intention":"quittance","resume":"Demande quittance/attestation","content":"Ca serait possible de m'envoyer l'attestation de loyer."},
        {"categorie":"charges","sous_intention":"régularisation charges","resume":"Demande remboursement charges","content":"J'avais reçu un courrier concernant les charges, ils doivent me rembourser mais je n'ai toujours pas ce remboursement."},
        {"categorie":"technique","sous_intention":"panne eau chaude","resume":"Absence eau chaude","content":"Depuis hier on a une panne, on a pas d'eau chaude, je veux savoir si ça va être réparé."},
        {"categorie":"technique","sous_intention":"fuite plomberie","resume":"Signalement fuite","content":"J'ai eu un dégât des eaux là haut, j'ai appelé mon assurance."},
        {"categorie":"nettoyage","sous_intention":"poubelles","resume":"Problème poubelles","content":"J'ai téléphoné hier par rapport aux poubelles, aux odeurs qui sortent du local poubelle."}
    ]
    out = []
    for i, ex in enumerate(examples):
        out.append({
            "id": f"example_{i}",
            "categorie": ex["categorie"],
            "sous_intention": ex["sous_intention"],
            "resume": ex["resume"],
            "source": "Exemples locataires",
            "content": ex["content"]
        })
    return out

def main():
    all_entries = []
    input_path = Path(INPUT_DIR)

    for file in input_path.glob("*"):
        if file.suffix.lower() in [".pdf", ".pptx"]:
            print(f"📄 Extraction : {file.name}")
            entries = file_to_chunks(file)
            all_entries.extend(entries)

    # ajout manuel des exemples locataires
    all_entries.extend(add_manual_examples())

    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(all_entries, f, indent=2, ensure_ascii=False)

    print(f"✅ Fichier JSON généré : {OUTPUT_FILE} ({len(all_entries)} entrées)")

if __name__ == "__main__":
    main()
