# obsidian-memory-plugin

Obsidian 보관소(vault)를 AI 코딩 에이전트의 영구 메모리이자 LLM Wiki로 쓰게 해 주는 플러그인 모음이다.
Claude Code, OpenCode, Google Antigravity, OpenAI Codex, Hermes Agent용 플러그인이 들어 있다. 다섯 플러그인은 같은 보관소와 같은 도구, 같은 규칙(`wiki/AGENTS.md`)을 함께 쓴다. 각 플러그인은 서로 의존하지 않으므로 필요한 것만 설치하면 된다.

에이전트는 세션이 끝나면 대화 내용을 잊는다. 이 플러그인은 에이전트가 하던 일, 사용자와 합의한 결정, 자신이 저지른 실수를 보관소의 Markdown 파일에 남기고 다음 세션을 시작할 때 그 내용을 다시 읽어 들인다. 같은 보관소에 문서·PDF·웹 글을 넣으면 에이전트가 출처를 기록하면서 요약·개념·인물 페이지로 정리한 위키를 함께 키운다.

## 주요 기능

- 세션 시작 시 작업 현황, 공유 결정, 최근 교정 기록, 검토를 마친 교훈을 문맥으로 자동 주입
- 압축(compaction)이나 세션 종료 전에 세션 초안을 자동 저장. 초안은 정본이 아니며 사용자가 검토한 뒤 정본으로 옮긴다
- 다른 에이전트의 개인 폴더, 추가 전용 결정 로그, RAW 원본을 건드리려 하면 사용자 확인을 요청하는 보호 훅
- 메모리 기록용 CLI(`done`, `decision`, `correction` 등): 형식·날짜·작성자 표기를 자동으로 맞춘다
- LLM Wiki 작업 흐름: INGEST(출처 수집·변환·요약), QUERY(위키 근거 답변), LINT(구조 점검), RECONCILE(새 근거 반영)
- 위키 링크 그래프와 링크 제안 검토 목록, 운영 점검 도구(Python 표준 라이브러리만 사용)
- 정본을 바꾸는 작업은 변경 제안 → 사용자 승인 → 적용 순서로만 진행 (proposal-first)

## 빠른 시작

필요: Node.js 18 이상, Python 3.9 이상, Obsidian 보관소 폴더.

```bash
git clone <this repo> ~/personal-projects/obsidian-memory-plugin
cd ~/personal-projects/obsidian-memory-plugin
node install.mjs                  # 대화형. 이 기기에 있는 도구를 찾아 모두 설치
```

비대화형 설치와 보관소 초기화:

```bash
node install.mjs all --yes --vault "~/Documents/agent-memory" --language Korean --device macbook --setup-vault
```

설치 후 각 도구를 다시 시작한다. Codex는 `/hooks`에서 obsidian-memory 훅을 신뢰해야 훅이 실행된다. 업데이트는 `git pull && node install.mjs --yes`.

## 문서

자세한 내용은 [위키](https://github.com/iceflower/obsidian-memory-plugin/wiki)에 정리했다.

| 문서 | 내용 |
|---|---|
| [에이전트 메모리 개념](https://github.com/iceflower/obsidian-memory-plugin/wiki/에이전트-메모리-개념) | 에이전트 메모리가 무엇이고 이 플러그인이 어떻게 나눠 저장하는지 |
| [LLM Wiki 개념](https://github.com/iceflower/obsidian-memory-plugin/wiki/LLM-Wiki-개념) | Karpathy의 LLM Wiki 패턴과 이 플러그인의 구현 |
| [보관소 구조](https://github.com/iceflower/obsidian-memory-plugin/wiki/보관소-구조) | 폴더 구성, 페이지 유형, 머리말(frontmatter), Git 정책 |
| [기능 상세](https://github.com/iceflower/obsidian-memory-plugin/wiki/기능-상세) | 훅, CLI, 위키 작업, 그래프, 운영 도구, 보호 장치 |
| [제안 우선 작업 흐름](https://github.com/iceflower/obsidian-memory-plugin/wiki/제안-우선-작업-흐름) | 변경 제안·승인·적용과 회상, 활동 기록, 다중 형식 수집 |
| [런타임별 통합](https://github.com/iceflower/obsidian-memory-plugin/wiki/런타임별-통합) | Claude Code · OpenCode · Antigravity · Codex · Hermes 차이 |
| [설치와 설정](https://github.com/iceflower/obsidian-memory-plugin/wiki/설치와-설정) | 설치기 옵션, 설정 파일과 키, 여러 기기·도구가 보관소 공유 |
| [개발 가이드](https://github.com/iceflower/obsidian-memory-plugin/wiki/개발-가이드) | 저장소 구조, 코어 공유 방식, 검사와 테스트 |

도구별 세부 사항은 `claude/README.md`, `antigravity/README.md`, `codex/README.md`, `hermes/README.md`에 있다.

## 출처와 라이선스

- 원본: [kkonstvol-lab/obsidian-memory](https://github.com/kkonstvol-lab/obsidian-memory) (MIT, `LICENSE.upstream`)
- 패턴 원형: Andrej Karpathy의 LLM Wiki — X 게시물 「LLM Knowledge Bases」(2026-04-02, https://x.com/karpathy/status/2039805659525644595)와 Gist [`llm-wiki.md`](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f)(2026-04-04)

> upstream README Credits는 핵심 패턴을 "Tobi Lutke's LLM Wiki idea"로 적었지만 이를 뒷받침하는 자료는 찾지 못했다. Tobi Lütke는 Karpathy Gist가 추천한 검색 도구 [qmd](https://github.com/tobi/qmd)의 저자다. 이 포트는 패턴 출처를 Karpathy로 표기한다.
