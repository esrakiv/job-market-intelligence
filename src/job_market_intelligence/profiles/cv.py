"""Create a usable private profile from a local CV."""

import json
import os
import re
import shutil
import subprocess
import zipfile
from pathlib import Path
from xml.etree import ElementTree

from job_market_intelligence.matching.skills import (
    _tokens,
    find_skill_mentions,
    is_esco_skill,
    skill_label,
)
from job_market_intelligence.profiles.schema import CandidateProfile


def extract_cv_text(path):
    path = Path(path).expanduser()
    suffix = path.suffix.lower()
    if suffix in {".txt", ".md"}:
        text = path.read_text(encoding="utf-8-sig")
    elif suffix == ".docx":
        try:
            with zipfile.ZipFile(path) as document:
                content = document.getinfo("word/document.xml")
                if content.file_size > 10_000_000:
                    raise ValueError("The DOCX document text exceeds 10 MB.")
                root = ElementTree.fromstring(document.read(content))
        except (zipfile.BadZipFile, KeyError, ElementTree.ParseError) as error:
            raise ValueError("Could not read the DOCX document.") from error
        ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
        text = "\n".join(" ".join(node.text or "" for node in paragraph.findall(".//w:t", ns))
                         for paragraph in root.findall(".//w:p", ns))
    elif suffix == ".pdf":
        reader = shutil.which("pdftotext")
        if not reader:
            raise ValueError("Install Poppler (pdftotext) for PDF support, or export the CV as DOCX or TXT.")
        try:
            text = subprocess.run([reader, "-layout", str(path.resolve()), "-"],
                                  capture_output=True, text=True, check=True, timeout=30).stdout
        except (subprocess.SubprocessError, UnicodeError) as error:
            raise ValueError("Could not extract text from the PDF.") from error
    else:
        raise ValueError("CV input must be TXT, MD, DOCX, or a text-based PDF.")
    if not text.strip():
        raise ValueError("The CV contains no extractable text. Export it as a text document first.")
    return text


def cv_skill_sections(text):
    skill_headings = {"skills", "technical skills", "core skills", "skills and tools", "technologies", "tools"}
    education_headings = {"education", "academic background", "qualifications", "education and languages", "languages and education", "education languages"}
    other_headings = {"experience", "work experience", "professional experience", "employment history", "projects", "summary", "profile", "certifications"}
    section = "work"
    work = []
    explicit_skills = set()
    for line in text.splitlines():
        head, separator, rest = line.partition(":")
        heading = " ".join(re.findall(r"[\w]+", head.casefold().replace("&", " and ")))
        if heading in skill_headings:
            section = "skills"
            line = rest if separator else ""
        elif heading in education_headings or heading in {"language", "languages", "language skills"}:
            section = "other"
            continue
        elif heading in other_headings:
            section = "work"
            line = rest if separator else ""
        if section == "other":
            continue
        work.append(line)
        if section == "skills":
            explicit_skills.update(
                tuple(_tokens(item.strip(" \t-."))) for item in re.split(r"[,;|•·]", line)
            )
    return "\n".join(work), explicit_skills


def cv_skill_evidence(text, taxonomy):
    work_text, explicit_skills = cv_skill_sections(text)
    all_mentions = find_skill_mentions(text, taxonomy)
    work_mentions = find_skill_mentions(work_text, taxonomy)
    metadata = getattr(taxonomy, "esco_metadata", {})
    skills = []
    esco_review = []
    language_mentions = []
    for skill, matched_terms in all_mentions.items():
        label = skill_label(skill, taxonomy)
        if is_esco_skill(skill):
            entry = metadata.get(skill, {})
            audit = {"name": skill, "label": label, "matched_terms": matched_terms}
            if entry.get("language"):
                language_mentions.append(audit)
                continue
            in_list = any(tuple(_tokens(term)) in explicit_skills for term in matched_terms)
            in_work = any(
                (tokens := tuple(_tokens(term))) in entry.get("preferred_terms", ())
                and (len(tokens) > 1 or entry.get("reuse_level") == "sector-specific")
                for term in work_mentions.get(skill, [])
            )
            if not in_list and not in_work:
                esco_review.append(audit)
                continue
            matched_terms = work_mentions.get(skill, matched_terms)
        skills.append({
            "name": skill,
            "label": label,
            "matched_terms": matched_terms,
            "status": "growth",
            "provenance": ["cv_mention_pending_review"],
        })
    return skills, {"esco_mentions": esco_review, "language_mentions": language_mentions}


def write_cv_profile(profile_id, cv_path, template_path, output_dir, taxonomy):
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", profile_id):
        raise ValueError("CV import requires a named lowercase profile, such as my_profile.")
    template = json.loads(Path(template_path).read_text(encoding="utf-8"))
    text = extract_cv_text(cv_path)
    skills, review = cv_skill_evidence(text, taxonomy)
    template["profile_id"] = profile_id
    # Preferences come from the explicit template. Do not infer location or work rights.
    template["evidence"] = {
        "skills": skills,
        "languages": [],
        "work_authorizations": [],
        "experience_years": None,
    }
    template["cv_review"] = review
    template["output"] = {"mode": "profile"}
    CandidateProfile.from_dict(template)
    output_path = Path(output_dir) / f"{profile_id}.local.json"
    output_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with open(output_path, "x", encoding="utf-8", opener=lambda path, flags: os.open(path, flags, 0o600)) as output:
            json.dump(template, output, indent=2, ensure_ascii=False)
            output.write("\n")
    except FileExistsError as error:
        raise ValueError(
            f"A local profile already exists at {output_path}. "
            f"Run it with --profile {profile_id} or select a new name for this CV."
        ) from error
    return output_path, len(skills), len(review["esco_mentions"]), len(review["language_mentions"])
