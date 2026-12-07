"""Builds the task files.

    .venv\\Scripts\\python.exe tasks\\build_task_test_sets.py

tasks/arith_sets.json      main study: four arithmetic sets (A1-A4, 300 problems each), one per condition.
                           None of them repeats a problem from another set or from 경민's 20.
tasks/task_test_sets.json  과제 테스트 mode (ACTIVE below).

Arithmetic is untimed and gives no right/wrong feedback (2026-12-07): the participant answers at their own
pace for task_seconds; answers are scored on the server only.

ARITH  경민's 5-minute arithmetic task (arithmetic_adaptive_25sec.html): his 20 fixed problems first,
       then more of the same form from a fixed seed, so every participant sees the same sequence.
       4 options [v-10, v, v+10, v+4] rotated by position, limit starts at 25 s and adapts
       (3 right in a row -> x0.9, 3 wrong/timeouts in a row -> x1.1), target accuracy shown as 85%.
WIKI   A harder reading passage: Korean Wikipedia featured article 「주계열」 (CC BY-SA 4.0),
       shortened and rewritten for the task, 20 questions, mostly inference.
EMAIL  지연's e-mail task. Put it in tasks/email_set.json (same format as a reading set:
       {"title", "intro", "passages": [{"id", "title", "text", "questions": [...]}]}) and run this again.
"""
import json
import random
from pathlib import Path

HERE = Path(__file__).resolve().parent

# ----------------------------------------------------------------------------- ARITH
KYUNGMIN = [[28, 47, 16], [63, -28, -14], [37, 26, 19], [82, -37, -16], [46, 29, 38], [54, -27, -38],
            [19, 48, 32], [93, -46, 18], [38, 57, 26], [72, -39, -24], [27, 36, 18], [65, -28, -17],
            [49, 23, 37], [83, -47, -26], [34, 58, 27], [76, -29, -13], [45, 36, 28], [91, -38, 17],
            [26, 59, 34], [67, -24, -18]]


def arith_item(i: int, a: int, b: int, c: int, prefix: str = "AR") -> dict:
    """경민's options [v-10, v, v+10, v+4], in a fixed random order per problem (seeded by its id) so the
    answer position has no pattern (rotating by i % 4 made the key repeat 2, 1, 4, 3) yet is the same for everyone."""
    v = a + b - c
    opts = [v - 10, v, v + 10, v + 4]
    random.Random(f"{prefix}{i + 1:03d}").shuffle(opts)
    text = f"{a} {'−' if b < 0 else '+'} {abs(b)} {'+' if c < 0 else '−'} {abs(c)}"
    return {"id": f"{prefix}{i + 1:03d}", "q": text, "options": [str(o) for o in opts], "answer": opts.index(v) + 1}


def two_digit(rnd: random.Random, lo: int = 12, hi: int = 98) -> int:
    while True:  # no 0 in the units digit, no repeated digits (like 경민's numbers)
        n = rnd.randint(lo, hi)
        if n % 10 and n // 10 != n % 10:
            return n


def more_problems(count: int, seed: int = 20261207) -> list[list[int]]:
    rnd, out = random.Random(seed), []
    while len(out) < count:
        a = two_digit(rnd, 19, 98)
        if rnd.random() < 0.5:   # a + b - c : carry, then borrow
            b, c = two_digit(rnd, 23, 69), two_digit(rnd, 13, 49)
            if (a % 10) + (b % 10) < 10 or ((a + b) % 10) >= (c % 10):
                continue
            row = [a, b, c]
        else:                    # a - b + c : borrow, then carry (stored as b<0, c<0 like 경민's)
            b, c = two_digit(rnd, 13, 59), two_digit(rnd, 13, 49)
            if (a % 10) >= (b % 10) or ((a - b) % 10) + (c % 10) < 10:
                continue
            row = [a, -b, -c]
        v = row[0] + row[1] - row[2]
        if 14 <= v <= 89 and row not in out and row not in KYUNGMIN:
            out.append(row)
    return out


ARITH = {
    "id": "ARITH", "type": "arith", "title": "암산 과제",
    "intro": "화면의 계산 문제의 답을 네 개 중에서 고릅니다. 키보드 1~4 또는 버튼으로 응답하세요.",
    "source": "경민 arithmetic_adaptive_25sec.html (20 fixed problems) + seeded problems of the same form",
    "items": [arith_item(i, *row) for i, row in enumerate(KYUNGMIN + more_problems(280))],
}

# Main study: the same generator continued past the 280 used above, cut into four sets of 300.
MAIN_PER_SET = 300
_main_rows = more_problems(280 + 4 * MAIN_PER_SET)[280:]
MAIN_SETS = [{
    "id": f"A{k + 1}", "type": "arith", "title": f"암산 {k + 1}",
    "intro": ARITH["intro"],
    "source": "seeded problems of 경민's form (a+b−c with carry then borrow, a−b+c with borrow then carry)",
    "items": [arith_item(i, *row, prefix=f"A{k + 1}-") for i, row in enumerate(_main_rows[k * MAIN_PER_SET:(k + 1) * MAIN_PER_SET])],
} for k in range(4)]

# ----------------------------------------------------------------------------- WIKI (hard)
WIKI_TEXT = """주계열은 별의 색과 밝기를 나타낸 도표(헤르츠스프룽-러셀 도표) 위에 나타나는 연속적인 별의 띠이다. 이 띠는 도표의 오른쪽 아래에서 왼쪽 위로 길게 가로지르며, 그 위에 놓인 별을 주계열성 또는 왜성이라고 부른다. 주계열은 대부분의 별이 일생에서 가장 오래 머무는 단계로, 이 시기의 별은 중심핵에서 수소를 융합해 헬륨과 에너지를 만든다. 주계열성은 핵융합으로 생긴 바깥쪽 압력과 자체 질량으로 생긴 안쪽 중력이 균형을 이루는 정역학적 평형 상태에 있다. 에너지 생산이 줄면 중심핵이 압축되어 온도와 압력이 오르고 융합이 다시 빨라지며, 반대로 생산이 늘면 별이 팽창해 중심핵의 압력이 줄어든다.

주계열 안에서 별의 위치는 주로 처음 질량에 따라 정해지며, 화학 조성도 약간 영향을 준다. 천문학자들은 주계열을 핵융합 방식에 따라 상위와 하위로 나눈다. 태양 질량의 약 1.5배 이하인 별은 수소를 여러 단계에 걸쳐 직접 헬륨으로 바꾸는 양성자-양성자 연쇄 반응을 주로 쓴다. 그보다 무거운 별은 탄소·질소·산소를 중간 단계물로 쓰는 CNO 순환을 주로 쓴다. 두 방식이 모두 효율적이 되는 중심 온도는 약 1800만 켈빈인데, 이 온도를 낼 수 있는 별의 질량이 태양의 약 1.5배이므로 이 값이 경계가 된다. 태양에서 CNO 순환이 만드는 에너지는 전체의 1.5%에 불과하지만, 태양 질량의 1.8배 이상인 별은 거의 모든 에너지를 CNO 순환으로 만든다.

에너지는 중심핵에서 표면으로 복사나 대류를 통해 전달된다. 대류는 복사보다 효율적이지만 온도 기울기가 가파른 곳에서만 일어난다. CNO 순환은 온도에 매우 민감해 융합이 중심부에 몰리므로, 무거운 별은 중심핵에서 대류가 일어나고 바깥층은 복사로 에너지를 전한다. 중심핵의 물질이 섞이면서 헬륨이 연소 지대에서 치워지므로 더 많은 수소를 태울 수 있다. 태양처럼 가벼운 별은 반대로 중심핵이 안정되어 있고 대류는 표면 가까이에서만 일어나서, 헬륨이 풍부한 중심핵을 수소가 풍부한 바깥층이 둘러싸게 된다. 태양 질량의 0.4배 이하인 별은 별 전체에서 대류가 일어나, 만들어진 헬륨이 골고루 섞이고 별은 매우 오랫동안 주계열에 머문다.

별의 수명은 태울 수 있는 수소의 양을 광도(단위 시간에 내보내는 에너지)로 나누어 대략 구한다. 연료의 양은 질량에 비례하지만, 광도는 대략 질량의 3.5제곱에 비례해 훨씬 빠르게 커진다. 그래서 무거운 별일수록 수명이 오히려 짧다. 가장 무거운 별은 주계열에 수백만 년밖에 머물지 못하지만, 태양 질량의 10분의 1 정도인 별은 1조 년 넘게 머물 수 있다. 태양이 주계열에 머무는 기간은 약 100억 년이다.

중심핵에 헬륨이 쌓이면 이를 보완하려고 중심의 온도와 압력이 서서히 올라가므로, 별은 나이를 먹으며 조금씩 밝아지고 커진다. 갓 태어난 태양의 밝기는 지금의 70% 정도였다. 이 때문에 주계열은 하나의 선이 아니라 폭이 있는 띠로 나타난다. 한 성단의 별들은 거의 동시에 태어났다고 볼 수 있으므로, 무거운 별부터 차례로 주계열을 떠난다. 별들이 주계열에서 꺾여 나가는 지점을 전환점이라 하며, 이 지점에 있는 별의 주계열 수명을 알면 성단의 나이를 추산할 수 있다."""

# (question, options, answer 1-based)
WIKI_Q = [
    ("주계열성이 '정역학적 평형 상태'에 있다는 것은 무엇과 무엇이 균형을 이룬다는 뜻인가?",
     ["수소의 양과 헬륨의 양", "핵융합으로 생긴 바깥쪽 압력과 안쪽으로 당기는 중력", "복사와 대류", "광도와 반지름"], 2),
    ("주계열성의 에너지 생산이 갑자기 줄어들면 어떤 일이 일어나는가?",
     ["중심핵이 압축되어 온도와 압력이 오르고 융합이 다시 빨라진다", "별이 팽창해 중심핵의 압력이 줄어든다",
      "별이 곧바로 주계열을 떠난다", "핵융합 방식이 CNO 순환으로 바뀐다"], 1),
    ("천문학자들이 주계열을 상위와 하위로 나누는 기준은?",
     ["별 표면의 색", "별의 나이", "중심핵에서 주로 일어나는 핵융합 방식", "지구로부터의 거리"], 3),
    ("상위·하위 주계열의 경계가 태양 질량의 약 1.5배인 이유로 지문에 제시된 것은?",
     ["그 질량부터 별 전체에서 대류가 일어나기 때문에", "그보다 무거운 별은 불안정하기 때문에",
      "관측된 별의 절반이 그보다 가볍기 때문에", "두 핵융합 방식이 모두 효율적이 되는 중심 온도를 낼 수 있는 질량이기 때문에"], 4),
    ("태양 질량의 1.2배인 주계열성이 에너지를 만드는 주된 방식으로 가장 알맞은 것은?",
     ["양성자-양성자 연쇄 반응", "CNO 순환", "두 방식을 절반씩", "헬륨 핵융합"], 1),
    ("태양 질량의 2배인 주계열성에 대한 설명으로 가장 알맞은 것은?",
     ["에너지의 대부분을 양성자-양성자 연쇄 반응으로 만든다", "중심핵이 안정되어 대류가 표면에서만 일어난다",
      "에너지의 거의 전부를 CNO 순환으로 만든다", "태양보다 주계열에 더 오래 머문다"], 3),
    ("태양이 만드는 에너지 중 CNO 순환이 차지하는 비율은?", ["0.4%", "1.5%", "18%", "70%"], 2),
    ("지문에 나온 대류에 대한 설명으로 옳은 것은?",
     ["복사보다 에너지를 덜 효율적으로 전달한다", "무거운 별에서는 주로 바깥층에서 일어난다",
      "태양에서는 중심핵에서 주로 일어난다", "온도 기울기가 가파른 곳에서만 일어난다"], 4),
    ("무거운 주계열성의 중심핵에서 대류가 일어나는 까닭은?",
     ["CNO 순환이 온도에 민감해 융합이 중심에 몰리고, 그 결과 온도 기울기가 가팔라지기 때문에",
      "중심핵에 헬륨이 전혀 없기 때문에", "바깥층이 중심핵보다 뜨겁기 때문에", "수소가 바깥층에만 남아 있기 때문에"], 1),
    ("무거운 별의 중심핵에서 대류가 일어날 때 생기는 효과는?",
     ["헬륨이 연소 지대에서 치워져 더 많은 수소를 태울 수 있다", "표면 온도가 크게 낮아진다",
      "주계열에 1조 년 넘게 머물게 된다", "핵융합 방식이 양성자-양성자 연쇄 반응으로 바뀐다"], 1),
    ("태양과 같은 별의 내부 구조로 알맞은 것은?",
     ["별 전체에서 대류가 일어난다", "중심핵에서 대류가 일어나고 바깥층은 복사로 에너지를 전한다",
      "헬륨이 풍부한 중심핵을 수소가 풍부한 바깥층이 둘러싸고 있다", "만들어진 헬륨이 별 전체에 고르게 섞여 있다"], 3),
    ("태양 질량의 0.3배인 별에 대해 지문으로부터 추론할 수 있는 것은?",
     ["중심핵에서만 대류가 일어난다", "만들어진 헬륨이 별 전체에 골고루 섞인다",
      "에너지의 대부분을 CNO 순환으로 만든다", "주계열에 수백만 년밖에 머물지 못한다"], 2),
    ("무거운 별일수록 주계열 수명이 짧은 이유로 가장 알맞은 것은?",
     ["무거울수록 태울 수 있는 수소가 적기 때문에", "무거운 별에서는 대류가 일어나지 않기 때문에",
      "무거운 별의 중심핵에는 헬륨이 쌓이지 않기 때문에", "질량이 늘어나는 것보다 광도가 훨씬 빠르게 커지기 때문에"], 4),
    ("주계열성 A의 질량이 주계열성 B의 2배라면, A의 광도는 B의 대략 몇 배인가? (2의 3.5제곱은 약 11)",
     ["2배", "약 4배", "약 11배", "약 35배"], 3),
    ("위 문항의 A와 B에서 A의 주계열 수명은 B의 대략 몇 배인가?",
     ["2배", "같다", "절반", "약 5분의 1"], 4),
    ("지문의 내용으로 볼 때, 지금부터 수억 년 뒤의 태양에 대한 예측으로 가장 알맞은 것은?",
     ["지금보다 점점 어두워진다", "밝기가 거의 변하지 않는다", "지금보다 조금 더 밝고 커진다", "곧바로 주계열을 떠난다"], 3),
    ("주계열이 하나의 선이 아니라 폭이 있는 띠로 나타나는 이유로 지문에 제시된 것은?",
     ["별이 나이를 먹으며 밝기와 크기가 조금씩 변하기 때문에", "관측 장비의 오차 때문에",
      "모든 주계열성의 질량이 같기 때문에", "별의 색이 모두 같기 때문에"], 1),
    ("전환점으로 성단의 나이를 추산할 수 있는 것은 어떤 전제 때문인가?",
     ["성단의 별들은 질량이 모두 같다", "성단의 별들은 거의 동시에 태어났다",
      "성단의 별들은 모두 CNO 순환을 쓴다", "성단의 별들은 지구로부터의 거리가 서로 크게 다르다"], 2),
    ("성단 X의 전환점에는 성단 Y의 전환점보다 가벼운 별들이 있다. 두 성단에 대해 추론할 수 있는 것은?",
     ["Y가 X보다 오래되었다", "X가 Y보다 오래되었다", "두 성단의 나이는 같다", "지문만으로는 알 수 없다"], 2),
    ("지문의 내용과 일치하지 않는 것은?",
     ["가장 무거운 별은 주계열에 수백만 년밖에 머물지 못한다", "태양이 주계열에 머무는 기간은 약 100억 년이다",
      "태양 질량의 10분의 1 정도인 별은 1조 년 넘게 주계열에 머물 수 있다", "주계열에서 별의 위치는 화학 조성만으로 정해진다"], 4),
]

WIKI = {
    "id": "WIKI", "type": "reading", "title": "독해 과제 (어려움)",
    "intro": "과학 지문을 읽고 문항에 답합니다. 지문은 문항을 푸는 동안 계속 볼 수 있습니다.",
    "source": "한국어 위키백과 「주계열」 (알찬 글, CC BY-SA 4.0)을 과제용으로 줄이고 고쳐 씀",
    "passages": [{"id": "W1", "title": "주계열", "text": WIKI_TEXT,
                  "questions": [{"id": f"W1Q{i + 1}", "q": q, "options": o, "answer": a}
                                for i, (q, o, a) in enumerate(WIKI_Q)]}],
}


def check_reading(s: dict) -> None:
    for p in s["passages"]:
        for q in p["questions"]:
            assert len(q["options"]) == 4 and 1 <= q["answer"] <= 4, q["id"]


# Sets used in the task test right now. 2026-12-08 pilot: arithmetic only.
# To bring the others back: ACTIVE = ["ARITH", "EMAIL", "WIKI"] (EMAIL needs tasks/email_set.json).
ACTIVE = ["ARITH"]


def main() -> None:
    sets = [ARITH, WIKI]
    email = HERE / "email_set.json"
    if email.exists() and "EMAIL" in ACTIVE:
        e = json.loads(email.read_text(encoding="utf-8"))
        e.update(id="EMAIL", type="reading")
        e.setdefault("title", "메일 과제")
        check_reading(e)
        sets.insert(1, e)
    check_reading(WIKI)
    for it in ARITH["items"]:
        v = int(it["options"][it["answer"] - 1])
        assert 10 <= v <= 99 and len(set(it["options"])) == 4, it
    sets = [s for s in sets if s["id"] in ACTIVE]
    out = {"_note": "과제 테스트용 세트. tasks/build_task_test_sets.py로 만듭니다. 직접 고치지 말고 스크립트를 고친 뒤 다시 실행하세요.",
           "sets": sets}
    for s in MAIN_SETS:
        for it in s["items"]:
            v = int(it["options"][it["answer"] - 1])
            assert 10 <= v <= 99 and len(set(it["options"])) == 4, it
    qs = [it["q"] for s in MAIN_SETS for it in s["items"]] + [it["q"] for it in ARITH["items"]]
    assert len(qs) == len(set(qs)), "a problem repeats across sets"
    main_out = {"_note": "본실험 과제(조건마다 한 세트). tasks/build_task_test_sets.py로 만듭니다. 직접 고치지 마세요.",
                "sets": MAIN_SETS}
    (HERE / "arith_sets.json").write_text(json.dumps(main_out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print("main:", ", ".join(f"{s['id']}({len(s['items'])})" for s in MAIN_SETS))
    (HERE / "task_test_sets.json").write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print("sets:", ", ".join(f"{s['id']}({len(s.get('items') or [q for p in s.get('passages', []) for q in p['questions']])})"
                            for s in sets), "| wiki chars:", len(WIKI_TEXT))


if __name__ == "__main__":
    main()
