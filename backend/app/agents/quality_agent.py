import json
from uuid import UUID

from app.agents.task_helpers import (
    mark_task_done,
    mark_task_failed,
    mark_task_running,
)
from app.services.database import db
from app.services.gemini_service import generate_json


ALLOWED_AGENTS = {"research", "copywriter", "design", "video"}


def validate_quality_result(quality_data: dict) -> dict:
    """Memvalidasi keputusan QA dan target revisi sebelum disimpan."""

    if not isinstance(quality_data, dict):
        raise RuntimeError("Hasil Quality Agent harus berupa JSON object.")

    decision = quality_data.get("decision")
    if decision not in ("approved", "needs_revision"):
        raise RuntimeError("Keputusan Quality Agent tidak valid.")

    score = quality_data.get("score")
    if isinstance(score, bool) or not isinstance(score, (int, float)):
        raise RuntimeError("score Quality Agent harus berupa angka.")
    if not 0 <= score <= 100:
        raise RuntimeError("score Quality Agent harus berada pada rentang 0-100.")

    issues = quality_data.get("issues", [])
    if not isinstance(issues, list):
        raise RuntimeError("Format issues Quality Agent tidak valid.")

    if decision == "approved":
        quality_data["revision_targets"] = []
        return quality_data

    targets = quality_data.get("revision_targets")
    if not isinstance(targets, list) or not targets:
        raise RuntimeError(
            "Quality Agent meminta revisi tetapi tidak menentukan revision_targets."
        )

    validated_targets = []
    seen_agents = set()

    for target in targets:
        if not isinstance(target, dict):
            raise RuntimeError("Format target revisi tidak valid.")

        agent = target.get("agent")
        reason = target.get("reason")
        affected_sections = target.get("affected_sections", [])

        if agent not in ALLOWED_AGENTS:
            raise RuntimeError(f"Nama agent untuk revisi tidak valid: {agent}")
        if agent in seen_agents:
            raise RuntimeError(f"Target revisi duplikat untuk agent: {agent}")
        seen_agents.add(agent)

        if not isinstance(reason, str) or not reason.strip():
            raise RuntimeError(f"Alasan revisi untuk {agent} kosong.")

        if not isinstance(affected_sections, list):
            raise RuntimeError(
                f"affected_sections untuk {agent} harus berupa list."
            )

        clean_sections = []
        for section in affected_sections:
            if not isinstance(section, str) or not section.strip():
                raise RuntimeError(
                    f"Setiap affected_sections untuk {agent} harus berupa teks."
                )
            clean_sections.append(section.strip())

        validated_targets.append({
            "agent": agent,
            "reason": reason.strip(),
            "affected_sections": clean_sections,
        })

    quality_data["revision_targets"] = validated_targets
    return quality_data


def run_quality_agent(run_id: UUID) -> dict:
    """Memeriksa hasil empat agent, menentukan keputusan, dan menyimpan hasil QA."""

    client = db()
    quality_task_id = None

    try:
        response = (
            client.table("agent_tasks")
            .select("*")
            .eq("run_id", str(run_id))
            .execute()
        )
        tasks = response.data or []

        required_agents = ("research", "copywriter", "design", "video")
        agent_results = {}

        for agent_name in required_agents:
            task = next(
                (
                    item for item in tasks
                    if item.get("agent_name") == agent_name
                    and item.get("status") == "done"
                ),
                None,
            )
            if not task:
                raise RuntimeError(f"Hasil {agent_name} belum tersedia.")
            if not isinstance(task.get("output_data"), dict):
                raise RuntimeError(
                    f"output_data {agent_name} harus berupa JSON object."
                )
            agent_results[agent_name] = task["output_data"]

        quality_task = next(
            (item for item in tasks if item.get("agent_name") == "quality"),
            None,
        )
        if not quality_task:
            raise RuntimeError("Quality task tidak ditemukan.")

        quality_task_id = quality_task["id"]
        mark_task_running(client, run_id, quality_task_id, "quality")

        prompt = f"""
Kamu adalah Quality Assurance Agent.

Periksa seluruh hasil pekerjaan berikut:
{json.dumps(agent_results, ensure_ascii=False)}

Periksa:
1. Research: sumber informasi, missing_information, dan fakta yang diasumsikan.
2. Copywriter: storytelling soft-selling, klaim yang didukung riset, CTA, dan kelengkapan platform.
3. Design: kesesuaian desain dengan fakta riset, klaim, harga, spesifikasi, dan detail visual.
4. Video: storyboard tepat 30 detik, hook, soft-selling, konsistensi visual dan narasi.
5. Platform: kelengkapan Facebook, Instagram, dan Threads.

Informasi dalam missing_information tidak boleh digunakan seolah-olah fakta terverifikasi.
Gunakan decision "approved" hanya jika seluruh hasil layak masuk tahap persiapan publikasi.
Gunakan "needs_revision" jika ada masalah yang perlu diperbaiki.

Jika needs_revision:
- Tentukan agent yang bertanggung jawab: research, copywriter, design, atau video.
- Sertakan alasan spesifik dan affected_sections.
- Masukkan semua agent yang benar-benar perlu diperbaiki.
- Jangan meminta revisi agent yang tidak bermasalah.
- Jika output agent hulu berubah, pertimbangkan dampaknya terhadap agent hilir.
- Jangan mengarang fakta atau memberikan instruksi yang bertentangan.

Keluarkan JSON valid dengan struktur:
{{
  "decision": "approved",
  "score": 0,
  "summary": "",
  "design_check": "",
  "video_check": "",
  "issues": [],
  "recommendations": [],
  "revision_targets": [],
  "platform_checks": {{
    "facebook": "",
    "instagram": "",
    "threads": ""
  }}
}}

score wajib angka 0-100.
revision_targets wajib berisi minimal satu target jika needs_revision.
Jika approved, revision_targets wajib [].
"""

        system_instruction = """
Kamu adalah Quality Assurance Agent yang kritis dan mengutamakan keakuratan.
Jangan meloloskan klaim yang tidak didukung riset.
Tentukan agent yang bertanggung jawab dan bagian yang perlu diperbaiki.
Nama agent yang diperbolehkan: research, copywriter, design, video.
score harus angka 0 sampai 100.
Keluarkan JSON valid tanpa markdown.
"""

        quality_data = generate_json(
            prompt=prompt,
            system_instruction=system_instruction,
        )
        quality_data = validate_quality_result(quality_data)

        mark_task_done(client, quality_task_id, quality_data)

        print(f"[Quality Agent] Decision: {quality_data['decision']}")
        for target in quality_data["revision_targets"]:
            print(
                f"[Quality Agent] Revision target: {target['agent']} | "
                f"{target['reason']}"
            )

        return {
            "agent_name": "quality",
            "status": "done",
            "output_data": quality_data,
        }

    except Exception as e:
        mark_task_failed(
            client, run_id, "quality", str(e), task_id=quality_task_id
        )
        raise RuntimeError(f"Quality Agent gagal: {str(e)}") from e
