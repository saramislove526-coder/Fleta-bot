"""보존된 대화/트레이스/피드백을 PII 마스킹된 SFT·DPO JSONL 데이터셋으로 내보내는 스크립트."""
import json
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from services.learning import scrub_pii_for_export


def export_jsonl(db_path: Path, out_dir: Path, limit: int = 2000) -> tuple[int, int]:
    if not db_path.exists():
        raise FileNotFoundError(f"DB 파일이 없습니다: {db_path}")

    out_dir.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        traces = conn.execute(
            "SELECT t.id, t.user_id, t.character_id, t.user_message, t.assistant_response, "
            "f.rating, f.correction_text "
            "FROM interaction_traces t "
            "LEFT JOIN feedback_events f ON f.trace_id = t.id "
            "WHERE t.user_message != '' AND t.assistant_response != '' "
            "ORDER BY t.id ASC LIMIT ?",
            (limit,),
        ).fetchall()

        sft_path = out_dir / "fleta_sft.jsonl"
        dpo_path = out_dir / "fleta_dpo.jsonl"
        sft_count = 0
        dpo_count = 0

        with sft_path.open("w", encoding="utf-8") as sf, dpo_path.open("w", encoding="utf-8") as df:
            for row in traces:
                u_msg = scrub_pii_for_export(row["user_message"])
                a_msg = scrub_pii_for_export(row["assistant_response"])
                rating = row["rating"]
                if rating is None or rating >= 1:
                    sf.write(json.dumps({
                        "messages": [
                            {"role": "user", "content": u_msg},
                            {"role": "assistant", "content": a_msg},
                        ],
                        "meta": {"trace_id": row["id"], "rating": rating},
                    }, ensure_ascii=False) + "\n")
                    sft_count += 1
                if rating == -1 and row["correction_text"]:
                    df.write(json.dumps({
                        "prompt": u_msg,
                        "chosen": scrub_pii_for_export(row["correction_text"]),
                        "rejected": a_msg,
                    }, ensure_ascii=False) + "\n")
                    dpo_count += 1
        return sft_count, dpo_count
    finally:
        conn.close()


def main() -> int:
    default_db = ROOT / "Fleta bot" / "database" / "bot.db"
    if not default_db.exists():
        default_db = ROOT / "database" / "bot.db"
    out_dir = ROOT / "exports"
    sft_n, dpo_n = export_jsonl(default_db, out_dir)
    print(f"Exported SFT={sft_n}, DPO={dpo_n} to {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
