
import json
import re
from uuid import UUID

from app.agents.task_helpers import (
    mark_task_done,
    mark_task_failed,
    mark_task_running,
)
from app.services.database import db
from app.services.gemini_service import generate_text


ALLOWED_AGENTS = {
    "research",
    "copywriter",
    "design",
    "video",
}


# =========================================================
# JSON PARSER
# =========================================================

def _to_dict(value):
    if isinstance(value, dict):
        return value

    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, dict) else {}
        except Exception:
            return {}

    return {}


def _strip_markdown_fences(text: str) -> str:
    cleaned = text.strip()

    cleaned = re.sub(
        r"^```(?:json)?\s*",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )

    cleaned = re.sub(
        r"\s*```$",
        "",
        cleaned,
    )

    return cleaned.strip()


def _extract_json_candidate(raw: str) -> str:
    """
    Mengambil JSON object atau array dari respons Gemini.
    Mengabaikan teks tambahan sebelum dan sesudah JSON.
    """

    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("Respons Gemini kosong.")

    cleaned = _strip_markdown_fences(raw)

    # Percobaan langsung.
    try:
        json.loads(cleaned)
        return cleaned
    except json.JSONDecodeError:
        pass

    # Cari awal JSON object atau array.
    start_positions = [
        position
        for position in (
            cleaned.find("{"),
            cleaned.find("["),
        )
        if position >= 0
    ]

    if not start_positions:
        raise ValueError(
            "Tidak ditemukan JSON object atau array."
        )

    start = min(start_positions)

    opening = cleaned[start]
    closing = "}" if opening == "{" else "]"

    depth = 0
    in_string = False
    escaped = False

    for index in range(start, len(cleaned)):
        char = cleaned[index]

        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False

            continue

        if char == '"':
            in_string = True

        elif char == opening:
            depth += 1

        elif char == closing:
            depth -= 1

            if depth == 0:
                return cleaned[start:index + 1]

    raise ValueError(
        "JSON tidak lengkap atau respons Gemini terpotong."
    )


def _parse_json_response(raw: str):
    """
    Parsing JSON dengan perbaikan ringan.
    """

    candidate = _extract_json_candidate(raw)

    try:
        return json.loads(candidate)

    except json.JSONDecodeError:
        # Menghapus trailing comma sebelum } atau ].
        repaired = re.sub(
            r",\s*([}\]])",
            r"\1",
            candidate,
        )

        return json.loads(repaired)


def _generate_quality_json(
    prompt: str,
    system_instruction: str,
) -> dict:
    """
    Menghasilkan JSON Quality Agent.

    Tahapan:
    1. Generate JSON dari Gemini.
    2. Parsing respons.
    3. Jika gagal, minta Gemini memperbaiki JSON.
    4. Jika tetap gagal, hentikan proses QA.
    """

    raw = generate_text(
        prompt=prompt,
        system_instruction=system_instruction,
        response_mime_type="application/json",
    )

    try:
        result = _parse_json_response(raw)

        if isinstance(result, dict):
            return result

        raise ValueError(
            "Quality Agent harus mengembalikan JSON object."
        )

    except Exception as first_error:
        print(
            "[Quality Agent] JSON parsing gagal: "
            f"{first_error}"
        )

    # Jangan menganggap hasil yang rusak sebagai approved.
    repair_prompt = f"""
Perbaiki respons berikut menjadi JSON object yang valid.

ATURAN:
- Pertahankan seluruh makna dan informasi.
- Jangan mengubah keputusan QA tanpa alasan.
- Jangan mengarang informasi baru.
- Jangan menghapus masalah atau target revisi yang sudah ada.
- Gunakan tanda kutip ganda untuk semua key dan string.
- Pastikan angka berupa angka, bukan string.
- Hapus trailing comma.
- Jangan gunakan Markdown.
- Keluarkan hanya JSON object.

RESPONS YANG HARUS DIPERBAIKI:
{raw[:18000]}
"""

    repaired_raw = generate_text(
        prompt=repair_prompt,
        system_instruction=(
            "Kamu adalah JSON repair engine. "
            "Tugasmu hanya memperbaiki sintaks JSON. "
            "Jangan mengubah keputusan atau isi QA."
        ),
        response_mime_type="application/json",
    )

    try:
        result = _parse_json_response(repaired_raw)

    except Exception as repair_error:
        raise RuntimeError(
            "Gemini menghasilkan JSON tidak valid "
            "meskipun sudah dilakukan perbaikan. "
            f"Detail: {repair_error}"
        ) from repair_error

    if not isinstance(result, dict):
        raise RuntimeError(
            "Hasil perbaikan JSON Quality Agent bukan object."
        )

    return result


# =========================================================
# PRODUCTION REQUIREMENTS
# =========================================================

def _get_required_agents(content_data: dict) -> set:
    """
    Menentukan agent yang wajib diperiksa berdasarkan
    strategi produksi dari Content Analyze.

    Research dan Copywriter selalu diperlukan.
    Design dan Video mengikuti production_requirements.
    """

    required = {
        "research",
        "copywriter",
    }

    production = _to_dict(
        content_data.get("production_requirements")
    )

    design_platforms = production.get(
        "design_platforms",
        [],
    )

    video_platforms = production.get(
        "video_platforms",
        [],
    )

    if isinstance(design_platforms, list):
        if design_platforms:
            required.add("design")

    if isinstance(video_platforms, list):
        if video_platforms:
            required.add("video")

    # Fallback jika production_requirements tidak tersedia.
    if not production:
        strategy = _to_dict(
            content_data.get("platform_strategy")
        )

        for platform_data in strategy.values():
            if not isinstance(platform_data, dict):
                continue

            if platform_data.get("design_required") is True:
                required.add("design")

            if platform_data.get("video_required") is True:
                required.add("video")

    return required


# =========================================================
# TASK COLLECTION
# =========================================================

def _collect_agent_results(tasks: list) -> tuple[dict, dict]:
    """
    Mengumpulkan output agent yang selesai.

    Agent berstatus skipped tidak dianggap gagal
    jika memang tidak dibutuhkan oleh strategi.
    """

    task_by_agent = {}

    for task in tasks:
        agent_name = task.get("agent_name")

        if agent_name:
            task_by_agent[agent_name] = task

    content_task = task_by_agent.get("content_analyze")

    if not content_task:
        raise RuntimeError(
            "Task Content Analyze tidak ditemukan."
        )

    if content_task.get("status") != "done":
        raise RuntimeError(
            "Content Analyze belum selesai."
        )

    content_data = _to_dict(
        content_task.get("output_data")
    )

    required_agents = _get_required_agents(
        content_data
    )

    agent_results = {}

    for agent_name in (
        "research",
        "copywriter",
        "design",
        "video",
    ):
        task = task_by_agent.get(agent_name)

        if agent_name not in required_agents:
            if task and task.get("status") not in (
                "done",
                "skipped",
            ):
                print(
                    f"[Quality Agent] {agent_name} "
                    "tidak diperlukan oleh strategi produksi."
                )

            continue

        if not task:
            raise RuntimeError(
                f"Task {agent_name} tidak ditemukan."
            )

        if task.get("status") != "done":
            raise RuntimeError(
                f"Hasil {agent_name} belum selesai. "
                f"Status: {task.get('status')}"
            )

        output_data = _to_dict(
            task.get("output_data")
        )

        if not output_data:
            raise RuntimeError(
                f"output_data {agent_name} kosong "
                "atau bukan JSON object."
            )

        agent_results[agent_name] = output_data

    return agent_results, content_data


# =========================================================
# QUALITY RESULT VALIDATION
# =========================================================

def validate_quality_result(quality_data: dict) -> dict:
    """
    Memvalidasi keputusan QA dan target revisi sebelum disimpan.
    """

    if not isinstance(quality_data, dict):
        raise RuntimeError(
            "Hasil Quality Agent harus berupa JSON object."
        )

    decision = quality_data.get("decision")

    if decision not in (
        "approved",
        "needs_revision",
    ):
        raise RuntimeError(
            "Keputusan Quality Agent tidak valid."
        )

    score = quality_data.get("score")

    if isinstance(score, bool) or not isinstance(
        score,
        (int, float),
    ):
        raise RuntimeError(
            "score Quality Agent harus berupa angka."
        )

    if not 0 <= score <= 100:
        raise RuntimeError(
            "score Quality Agent harus berada "
            "pada rentang 0-100."
        )

    issues = quality_data.get("issues", [])

    if not isinstance(issues, list):
        raise RuntimeError(
            "Format issues Quality Agent tidak valid."
        )

    recommendations = quality_data.get(
        "recommendations",
        [],
    )

    if not isinstance(recommendations, list):
        raise RuntimeError(
            "Format recommendations Quality Agent tidak valid."
        )

    if decision == "approved":
        quality_data["revision_targets"] = []
        return quality_data

    targets = quality_data.get("revision_targets")

    if not isinstance(targets, list) or not targets:
        raise RuntimeError(
            "Quality Agent meminta revisi tetapi "
            "tidak menentukan revision_targets."
        )

    validated_targets = []
    seen_agents = set()

    for target in targets:
        if not isinstance(target, dict):
            raise RuntimeError(
                "Format target revisi tidak valid."
            )

        agent = target.get("agent")
        reason = target.get("reason")
        affected_sections = target.get(
            "affected_sections",
            [],
        )

        if agent not in ALLOWED_AGENTS:
            raise RuntimeError(
                f"Nama agent untuk revisi tidak valid: {agent}"
            )

        if agent in seen_agents:
            raise RuntimeError(
                f"Target revisi duplikat untuk agent: {agent}"
            )

        seen_agents.add(agent)

        if not isinstance(reason, str) or not reason.strip():
            raise RuntimeError(
                f"Alasan revisi untuk {agent} kosong."
            )

        if not isinstance(affected_sections, list):
            raise RuntimeError(
                f"affected_sections untuk {agent} "
                "harus berupa list."
            )

        clean_sections = []

        for section in affected_sections:
            if (
                not isinstance(section, str)
                or not section.strip()
            ):
                raise RuntimeError(
                    f"Setiap affected_sections untuk "
                    f"{agent} harus berupa teks."
                )

            clean_sections.append(
                section.strip()
            )

        validated_targets.append({
            "agent": agent,
            "reason": reason.strip(),
            "affected_sections": clean_sections,
        })

    quality_data["revision_targets"] = validated_targets

    return quality_data


# =========================================================
# QUALITY PROMPT
# =========================================================

def _build_quality_prompt(
    agent_results: dict,
    content_data: dict,
) -> str:
    """
    Membuat prompt QA berdasarkan agent yang benar-benar
    dijalankan oleh strategi Content Analyze.
    """

    active_agents = list(agent_results.keys())

    checks = [
        "1. Research: sumber informasi, missing_information, "
        "dan fakta yang diasumsikan.",
        "2. Copywriter: storytelling soft-selling, klaim "
        "yang didukung riset, CTA, dan kelengkapan platform.",
    ]

    if "design" in active_agents:
        checks.append(
            "3. Design: kesesuaian desain dengan fakta riset, "
            "klaim, harga, spesifikasi, dan detail visual."
        )

    if "video" in active_agents:
        checks.append(
            "4. Video: durasi 15-20 detik, hook, soft-selling, "
            "konsistensi visual, dan narasi."
        )

    checks.append(
        "5. Platform: kesesuaian format dengan strategi "
        "platform dari Content Analyze."
    )

    checks_text = "\n".join(checks)

    return f"""
Kamu adalah Quality Assurance Agent.

Periksa hasil pekerjaan agent berikut:

{json.dumps(agent_results, ensure_ascii=False, default=str)}

STRATEGI CONTENT ANALYZE:
{json.dumps(content_data, ensure_ascii=False, default=str)}

AGENT YANG DIJALANKAN:
{json.dumps(active_agents, ensure_ascii=False)}

PEMERIKSAAN WAJIB:

{checks_text}

ATURAN VALIDASI:

1. Informasi dalam missing_information tidak boleh digunakan
   seolah-olah merupakan fakta yang telah terverifikasi.

2. Jangan meloloskan klaim produk yang tidak didukung Research.

3. Jangan meminta revisi Design jika Design memang tidak
   diperlukan oleh strategi produksi.

4. Jangan meminta revisi Video jika Video memang tidak
   diperlukan oleh strategi produksi.

5. Video yang diperiksa harus memiliki durasi 15-20 detik.

6. Gunakan decision "approved" hanya jika semua hasil
   agent yang diwajibkan strategi produksi layak.

7. Gunakan "needs_revision" jika ada masalah yang perlu
   diperbaiki.

8. Jika needs_revision:
   - Tentukan agent yang bertanggung jawab.
   - Sertakan alasan yang spesifik.
   - Sertakan affected_sections.
   - Masukkan hanya agent yang benar-benar perlu diperbaiki.
   - Pertimbangkan dampak perubahan agent hulu terhadap hilir.
   - Jangan membuat target revisi untuk agent yang tidak dijalankan.
   - Jangan mengarang fakta.

9. Score harus berupa angka 0 sampai 100.

10. Jika approved, revision_targets harus [].

11. Jika needs_revision, revision_targets wajib berisi
    minimal satu target.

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

Jika Design tidak dijalankan, design_check dapat diisi
"Tidak diperlukan berdasarkan strategi Content Analyze".

Jika Video tidak dijalankan, video_check dapat diisi
"Tidak diperlukan berdasarkan strategi Content Analyze".

Jangan mengubah struktur JSON.
"""


# =========================================================
# MAIN QUALITY AGENT
# =========================================================

def run_quality_agent(run_id: UUID) -> dict:
    """
    Memeriksa hasil agent, menentukan keputusan,
    dan menyimpan hasil Quality Assurance.
    """

    client = db()
    quality_task_id = None

    try:
        # -------------------------------------------------
        # 1. LOAD TASKS
        # -------------------------------------------------

        response = (
            client.table("agent_tasks")
            .select("*")
            .eq("run_id", str(run_id))
            .execute()
        )

        tasks = response.data or []

        quality_task = next(
            (
                item
                for item in tasks
                if item.get("agent_name") == "quality"
            ),
            None,
        )

        if not quality_task:
            raise RuntimeError(
                "Quality task tidak ditemukan."
            )

        quality_task_id = quality_task["id"]

        mark_task_running(
            client,
            run_id,
            quality_task_id,
            "quality",
        )

        # -------------------------------------------------
        # 2. COLLECT AGENT RESULTS
        # -------------------------------------------------

        agent_results, content_data = (
            _collect_agent_results(tasks)
        )

        print(
            "[Quality Agent] Active agents: "
            f"{', '.join(agent_results.keys())}"
        )

        # -------------------------------------------------
        # 3. BUILD PROMPT
        # -------------------------------------------------

        prompt = _build_quality_prompt(
            agent_results,
            content_data,
        )

        system_instruction = """
Kamu adalah Quality Assurance Agent yang kritis,
objektif, dan mengutamakan keakuratan.

Jangan meloloskan klaim yang tidak didukung riset.

Tentukan agent yang benar-benar bertanggung jawab
dan bagian yang perlu diperbaiki.

Nama agent yang diperbolehkan:
research, copywriter, design, video.

Jangan meminta revisi agent yang tidak dijalankan.

Score harus berupa angka 0 sampai 100.

Keluarkan JSON object valid tanpa Markdown.
"""

        # -------------------------------------------------
        # 4. GENERATE QUALITY RESULT
        # -------------------------------------------------

        quality_data = _generate_quality_json(
            prompt=prompt,
            system_instruction=system_instruction,
        )

        # -------------------------------------------------
        # 5. VALIDATE RESULT
        # -------------------------------------------------

        quality_data = validate_quality_result(
            quality_data
        )

        # Pastikan revision target mengacu pada agent
        # yang memang dijalankan dalam workflow.
        active_agents = set(agent_results.keys())

        for target in quality_data["revision_targets"]:
            if target["agent"] not in active_agents:
                raise RuntimeError(
                    "Quality Agent memberikan target revisi "
                    f"untuk agent yang tidak dijalankan: "
                    f"{target['agent']}"
                )

        # -------------------------------------------------
        # 6. SAVE RESULT
        # -------------------------------------------------

        mark_task_done(
            client,
            quality_task_id,
            quality_data,
        )

        print(
            "[Quality Agent] Decision: "
            f"{quality_data['decision']}"
        )

        print(
            "[Quality Agent] Score: "
            f"{quality_data['score']}"
        )

        for target in quality_data["revision_targets"]:
            print(
                "[Quality Agent] Revision target: "
                f"{target['agent']} | "
                f"{target['reason']}"
            )

        return {
            "agent_name": "quality",
            "status": "done",
            "output_data": quality_data,
        }

    except Exception as e:
        print(
            "[Quality Agent] ERROR: "
            f"{str(e)}"
        )

        mark_task_failed(
            client,
            run_id,
            "quality",
            str(e),
            task_id=quality_task_id,
        )

        raise RuntimeError(
            f"Quality Agent gagal: {str(e)}"
        ) from e
