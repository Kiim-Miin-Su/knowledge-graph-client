# knowledge-graph-client

Obsidian Vault의 Markdown 노트를 검사하고, 수집함에 적은 메모를 정해진 형식의 노트로 정리하는 로컬 도구다. 폰에서 Notion에 적은 메모는 [knowledge-graph-sync](https://github.com/Kiim-Miin-Su/knowledge-graph-sync) 서버에서 받아 온다. 기본으로는 AI를 부르지 않는다. AI 앱을 직접 연결했을 때만, 그 앱이 검색한 노트가 앱으로 전달된다. AI 대화 기록을 켰을 때만, 대화를 요약하려고 그 대화를 나눈 도구를 한 번씩 부른다. 학습 코칭을 켰을 때만, 한 주에 한 번 Claude Code를 부른다.

## 설치

Python 3.9 이상이 필요하다.

```bash
python3 -m venv .venv
.venv/bin/pip install -U pip
.venv/bin/pip install -e '.[dev]'
git config core.hooksPath .githooks   # 커밋 전에 개인 노트와 토큰이 섞였는지 검사
export KG_VAULT="$HOME/내-vault"       # Notes 폴더가 들어 있는 곳
```

## 사용

| 명령 | 하는 일 |
|---|---|
| `.venv/bin/kg check` | `Notes/`의 노트를 검사한다. 파일을 바꾸지 않는다. `--json`은 프로그램이 읽는 형태로 보여준다. |
| `.venv/bin/kg intake` | 수집함(`Notes/Inbox/`) 메모가 어떻게 바뀔지 보여준다. 저장하지 않는다. |
| `.venv/bin/kg intake --apply` | 원본을 백업하고 저장한다. 파일 위치와 이름은 그대로 둔다. |
| `.venv/bin/kg restore Notes/Inbox/메모.md` | 정리하기 전 내용으로 되돌린다. 옮긴 노트는 지금 경로를 적으면 원래 폴더로 돌아간다. |
| `.venv/bin/kg search 결제 취소` | 내 노트를 찾는다. `--exact`는 적은 그대로만, `--ai`는 AI 앱에 보이는 노트에서만 찾는다. |
| `.venv/bin/kg concept list` | 개념의 이름, 별칭, 대분류, 상위 개념과 등록 상태를 보여준다. |
| `.venv/bin/kg concept add Outbox --part-of MSA` | 새 개념이 규칙에 맞는지 보여준다. `--apply`를 붙이면 만들고 등록한다. |
| `.venv/bin/kg concept register` | 직접 만들거나 고친 개념을 검사한다. `--apply`를 붙이면 등록한다. |
| `.venv/bin/kg propose` | AI가 고른 연결을 검사해 노트에 적는다. |
| `.venv/bin/kg review` | 지난번에 함께 본 뒤 바뀐 노트와 빠진 것을 보여준다. `--done`은 본 것으로 표시한다. 노트는 바꾸지 않는다. |
| `.venv/bin/kg pull` | 서버가 모은 폰 메모를 `Notes/Inbox/`에 받는다. `--watch 30`을 붙이면 30초마다 되풀이한다. |
| `.venv/bin/kg chat status` | AI 대화 중 정리를 기다리는 것과 정리한 결과를 보여준다. |
| `.venv/bin/kg learning open` | 학습 코칭 화면을 브라우저에서 연다. `status`는 지금 코칭과 마지막으로 보낸 결과를 보여준다. |
| `.venv/bin/kg learning log 유실을 재현했다` | 지금 코칭에 한 것을 남긴다. 끝냈으면 `done`, 건너뛰면 `skip` 뒤에 결과나 이유를 적는다. |
| `.venv/bin/kg held` | 자동으로 반영하지 않은 변경과 이유를 보여준다. `--take ID`는 받은 원문을 쓰고 `--drop ID`는 버린다. |

종료 코드는 정상 0, 오류나 보류가 있으면 1, 실행할 수 없으면 2다.

## 노트 형식

노트는 모두 Vault의 `Notes/` 아래에 둔다. AI에 보일지는 폴더가 아니라 노트의 `ai` 값으로 정한다. 예전처럼 `Local/`과 `Sync/`로 나눠 두었다면 두 폴더의 내용을 `Notes/`로 옮긴다.

- 맨 위 YAML 속성: `schema_version`, `id`, `type`, `kind`, `domains`, `context_ids`, `aliases`, `ai`, `publication_candidate`
- 제목(`#`) 하나와 `## 원문`, `## 내 기록`, `## 참조`, `## AI 제안` 네 구역
- `type/kind`: `record/capture`, `record/study`, `record/question`, `record/decision`, `record/experiment`, `record/troubleshooting`, `record/reference`, `knowledge/concept`, `context/project`
- 파일명은 자동 생성 기본값 `n-<id>.md` 또는 제목을 바탕으로 정한 이름을 쓸 수 있다. 식별자는 YAML의 `id`다. 파일 이름을 바꿀 때는 기존 Markdown 링크와 목차의 경로도 함께 바꾼다.

프로그램이 만드는 노트(폰 메모, AI 대화, `kg concept add`, `kg intake`)의 `내 기록`에는 그 종류의 템플릿(Vault의 `templates/`)에 있는 양식을 넣는다. `내 기록`에 적은 글이나 그 종류의 소제목이 이미 있으면 넣지 않는다. 템플릿을 고치면 그 뒤에 만드는 노트부터 새 양식을 쓴다. 코칭 노트는 `내 기록`에 글이 있으면 시작한 것으로 세므로 양식을 넣지 않는다. Notion 템플릿으로 쓴 폰 메모에도 넣지 않는다([폰 메모를 받을 때](#폰-메모를-받을-때)).

형식 외에 중복 ID, 끊어지거나 여러 곳을 가리키는 링크, 잘못된 관계(`- STUDIES [[n-id|이름]]`)를 찾는다. 코드 안의 제목과 링크, AI 제안 구역의 링크는 세지 않는다.

이름이 제각각이 되지 않게 아래도 살핀다. 제목이 같은 개념은 오류이고 나머지는 주의다.

- `내 기록`의 소제목(`###`)이 Vault의 `templates/`에 없는 것
- `domains`의 값이 `templates/domains.md`의 목록에 없는 것. 이 파일이 없으면 검사하지 않는다
- 이름이나 별칭이 겹치는 개념, 상위 개념이 둘 이상인 개념, 등록하지 않은 개념

## 분류와 개념

- 대분류는 `domains`다. 쓸 수 있는 값은 내가 `templates/domains.md`에 `- Dev`처럼 한 줄씩 적는다.
- 중분류와 소분류는 개념 노트(`knowledge/concept`)의 `- PART_OF [[n-id|상위 개념]]`이다. 상위 개념은 하나만 둔다.
- 개념은 등록한 것만 분류와 AI의 선택에 쓴다. 제목, 별칭, 대분류, 상위 개념을 고치면 `바뀜`이 되어 다시 등록해야 한다. 설명은 자유롭게 고쳐도 된다.
- 등록하지 않은 개념에 직접 건 링크도 검색에서는 따라간다.
- 등록 기록은 `~/.knowledge-graph-client/concepts.sqlite`에 둔다. 지우면 모두 `미등록`이 되고, 노트는 바뀌지 않는다.

## 지키는 것

- 이미 ID가 있는 파일은 고치지 않는다. 여러 번 실행해도 노트가 늘거나 ID가 바뀌지 않는다.
- 메모의 글자는 `원문`에 그대로 남는다. 구역과 겹치지 않도록 제목 단계만 내리고 앞뒤의 빈 줄을 뺀다.
- 원본은 Vault 밖(`~/.knowledge-graph-client/backups`)에 저장한다. 자동으로 지우지 않는다.
- 읽은 뒤 저장하기 전에 파일이 바뀌었으면 저장하지 않는다. 정리한 뒤 편집한 파일은 되돌리지 않는다.
- YAML이 깨졌거나 구역이 일부만 있는 메모는 추측하지 않고 이유와 함께 보류한다.
- `ai`를 적지 않은 메모는 정리하면 `ai: "external"`이 되어 AI 앱에 보인다. 숨길 메모에는 정리하기 전에 속성으로 `ai: "off"`를 적는다. 적혀 있는 값은 바꾸지 않는다.
- 작성일을 추정하지 않으므로 `created_on`은 자동으로 채우지 않는다.

## 검색

- 직접 맞는 노트를 찾고, 거기서 링크를 두 단계까지 따라가 관련도 순으로 보여준다. 연결로 찾은 노트에는 지나온 길을 적는다.
- `AI 제안` 구역의 링크는 따라가지 않는다. 가리키는 노트가 없거나 여럿인 링크도 따라가지 않는다.
- 색인은 `~/.knowledge-graph-client/index.sqlite`에 둔다. 검색할 때마다 바뀐 노트만 다시 읽으며, 파일을 지워도 다시 만들어진다. 노트는 바꾸지 않는다.
- 템플릿의 소제목 아래에 답을 적지 않았으면 그 칸은 찾지 않는다. 빈 양식만 있는 노트는 제목과 별칭으로 찾는다. 템플릿을 고치면 다음 검색 때 노트를 모두 다시 읽는다.
- 글자로 찾으므로 `쿠버네티스`로 `Kubernetes`만 적힌 노트는 찾지 못한다. 자주 쓰는 다른 이름은 노트의 `aliases`나 `keywords`에 적는다.

### AI 앱에서 검색

Python 3.11 이상에서 `.venv/bin/pip install -e '.[mcp]'`로 추가 설치한 뒤, AI 앱의 MCP 설정에 아래처럼 등록한다. 경로는 모두 절대 경로로 적는다.

```json
{
  "mcpServers": {
    "knowledge-graph": {
      "command": "/절대/경로/knowledge-graph-client/.venv/bin/kg",
      "args": ["--vault", "/절대/경로/내-vault", "mcp"]
    }
  }
}
```

**AI 앱이 찾은 노트의 내용은 그 앱의 회사로 전송된다.** 그래서 속성이 `ai: "external"`인 노트만 보인다. 어느 폴더에 있는지나 `sync` 값은 보지 않는다. `ai`가 `off`나 `local`인 노트와 형식을 읽을 수 없는 노트는 보이지 않고 연결을 따라갈 때도 지나지 않는다. 폰에서 새로 받는 메모는 `external`로 만들어지며, 숨기려면 `off`로 바꾼다. AI 앱이 노트를 바꾸는 길은 아래의 두 가지와, 내가 말한 [코칭](#코칭)의 진행을 적는 것뿐이다.

### 바뀐 노트를 AI와 같이 보기

AI 앱에서 "노트 같이 보자"라고 하면, 지난번에 함께 본 뒤 바뀐 노트를 다섯 개씩 읽고 분류, 연결, 위치를 번호로 추천한다. 고른 번호만 노트에 반영한다. 대화 기록 hook을 등록했으면 그날 첫 대화에서 AI가 답을 마친 뒤 한 번 묻는다. 코칭을 묻는 날에는 다음 날로 미룬다.

| 빠진 것 | 고르면 바뀌는 곳 |
|---|---|
| 양식 | 메모에 노트 양식을 입힌다 |
| 대분류가 비었거나 목록에 없음 | 속성 `domains` |
| 종류가 `capture` | 속성 `kind` |
| 상위 개념, 이어 둘 노트 | `참조`에 관계 한 줄 |
| `참조`의 끊긴 링크 | 그 링크. 본문의 링크는 위치만 알린다 |
| 등록하지 않은 개념 노트 | 개념 등록 |
| 수집함에 있음 | `Notes/` 안의 `Study`, `Questions`, `Troubleshooting`, `References`, `Decisions`, `Experiments`, `Concepts`, `Projects` |

- 바뀌었는지는 제목, `원문`, `내 기록`의 글로만 판단한다. 마지막으로 저장하고 10분이 지난 노트만 본다. 처음에는 모든 노트가 바뀐 것으로 나온다. 볼 필요가 없으면 `kg review --done`으로 넘긴다.
- `내 기록`에 템플릿의 안내 상자, 빈 표, 체크박스만 남아 있으면 빈 칸으로 알린다.
- `원문`과 `내 기록`에 적은 글은 바꾸지 않는다. 종류를 정할 때만, 적은 글이 없는 `내 기록`의 양식을 그 종류의 양식으로 바꾼다. Notion 템플릿으로 쓴 폰 메모는 양식을 비운다. AI가 읽은 뒤 노트가 바뀌었으면 반영하지 않는다.
- 거절한 분류와 종류는 같은 노트에, 거절한 연결은 같은 근거로 다시 추천하지 않는다. `kg restore`로 되돌린 추천도 거절한 것으로 본다. 양식이 없는 메모의 거절은 기억하지 않는다.
- 옮기면 링크가 끊기는 노트와 같은 이름의 파일이 있는 노트는 옮기지 않는다.
- AI에 숨긴 노트는 수만 전달한다. 제목은 터미널에서 `kg review`를 직접 실행하면 보인다.
- 이 기능에서 노트를 바꾸는 도구는 `apply_review` 하나이고, 앱이 실행하기 전에 묻는다.

Claude Code는 도구에 적힌 표시(`anthropic/requiresUserInteraction`)를 보고 자동 승인 중에도 부를 때마다 묻는다. `~/.claude/settings.json`에 아래처럼 적어 두면 이 표시를 읽지 못하는 버전에서도 묻는다.

```json
{"permissions": {"ask": ["mcp__knowledge-graph__apply_review"]}}
```

Codex는 `~/.codex/config.toml`에 적어야 묻는다. `approvals_reviewer`는 맨 위에 적는다. 이 값이 `"auto_review"`이면 사람 대신 AI가 승인해 묻지 않고 반영할 수 있고, 데스크톱 앱은 그것이 기본값이다. Codex의 다른 승인에도 함께 적용된다.

```toml
approvals_reviewer = "user"

[mcp_servers.knowledge-graph.tools.apply_review]
approval_mode = "prompt"
```

### AI가 연결을 제안하기

MCP 설정의 `args`에서 `"mcp"` 뒤에 `"--propose"`를 더하면 AI 앱이 연결을 제안할 수 있다. 이때 생기는 `propose_links`도 노트에 적으므로, 실행 전에 묻게 하려면 위 설정에 같은 모양으로 더한다. 터미널을 쓰는 AI는 같은 일을 `kg concept list --ai --json`과 `kg propose`로 한다.

```bash
echo '{"note_id": "노트 ID", "links": [{"relation": "APPLIES", "target_id": "개념 ID", "evidence": "메모에 있는 구절"}],
       "new_concepts": [{"name": "새 개념", "evidence": "메모에 있는 구절"}]}' | .venv/bin/kg propose
```

- AI는 등록한 개념의 ID와 정해진 관계 중에서 고르고, 근거로 `원문`이나 `내 기록`의 구절을 그대로 붙인다. 프로그램이 이를 검사하고, 맞지 않으면 이유를 돌려준다.
- 대분류가 겹치는 개념과의 `RELATED_TO`만 `참조`에 `자동` 표시와 함께 바로 적는다. 나머지 관계와 새 개념 후보는 `AI 제안`에 적는다.
- `AI 제안`의 줄을 `참조`로 옮기면 채택한 것이고, 지우면 거절한 것이다. 거절한 제안은 근거가 달라야 다시 적는다.
- 새 개념을 만드는 도구는 AI 앱에 주지 않는다. 이미 있는 개념 노트의 등록만 `apply_review`로 할 수 있다. 터미널을 쓰는 AI는 `kg concept`에 `--apply`를 붙일 수 있으므로, 미리보기를 보여 주고 허락받은 뒤에만 실행하도록 지침에 적는다.

## AI 대화를 학습 기록으로 남기기

Claude Code와 Codex의 hook에 아래 명령을 등록하면, 부탁하지 않아도 대화가 `Notes/Chats/`의 노트로 정리된다.

| 도구 | 파일 | 등록할 사건 |
|---|---|---|
| Claude Code (터미널, VS Code, 데스크톱 앱의 Code 탭) | `~/.claude/settings.json`의 `hooks` | `UserPromptSubmit`, `Stop` |
| Codex | `~/.codex/hooks.json`의 `hooks`. 등록한 뒤 Codex에서 `/hooks`로 승인한다 | `UserPromptSubmit`, `Stop` |

```json
{"hooks": [{"type": "command", "timeout": 5, "command": "/절대/경로/.venv/bin/kg --vault /절대/경로/내-vault chat hook --from claude"}]}
```

Codex에는 `--from codex`로 적는다. 정리는 `kg service install`에 `--chat`을 붙이면 1분마다 확인하고, `kg chat write`로 직접 할 수도 있다.

1. **모으기** · 내 질문과 AI의 마지막 답만 Vault 밖의 `~/.knowledge-graph-client/chats/`에 둔다. 토큰, 비밀번호, 이메일, 전화번호는 저장하기 전에 가린다. 붙여 넣은 글은 글자 수만 남긴다. 명령 실행 결과와 파일 내용, 하위 에이전트와 스크립트로 돌린 대화, 다른 AI가 보낸 글과 그 답, 답 끝에 붙은 바뀐 노트와 코칭 안내는 모으지 않는다. 노트로 정리하고 30일이 지나면 지운다.
2. **정리하기** · 10분 동안 멈춘 대화를 한 장으로 요약한다. Claude와의 대화는 `claude`가, Codex와의 대화는 `codex`가 요약하므로 다른 회사로 보내지 않는다. 구독 사용량을 쓰며 하루 20번까지만 부른다. 짧은 대화와 실행만 시킨 대화는 노트로 만들지 않는다. 이어서 나눈 대화는 같은 노트를 고친다.

   새 대화 노트의 제목은 관련 노트와 같은 주제명을 사용하고, `상위 주제 · 구체 질문`으로 적는다. 단일 개념은 이름만 쓴다. 같은 대화가 이어지면 이미 저장된 제목을 유지한다. 대화 정보는 `원문`의 정보 카드, 미검토 설명은 `AI 제안`의 요약 카드, 다음 할 일은 체크 목록으로 표시한다.

3. **같이 볼지 묻기** · 그날 첫 질문 때 바뀐 노트가 있으면, AI가 답한 뒤 같이 볼지 한 번 묻는다. AI에 보이는 노트가 바뀌지 않았으면 묻지 않는다.
4. **관련 노트 붙이기** · 질문에 노트의 제목이나 별칭이 나오면 그 노트를 대화에 붙인다. 이 Mac에서 찾으므로 AI를 부르지 않으며, AI 앱에서 검색할 때와 같은 노트만 보인다.

대화 직후 Mac을 꺼도 빠지지 않게 다음과 같이 처리한다.

- 질문과 답은 받는 즉시 디스크에 저장한다. 정리하기 전이나 정리하는 도중에 꺼지면 다음에 로그인했을 때 이어서 정리한다. 며칠 뒤에 켜도 같다.
- 답을 받기 전에 꺼졌거나 hook이 실행되지 못했으면, 두 도구가 저장한 대화 파일(`~/.claude/projects`, `~/.codex/sessions`)에서 빠진 글만 찾아 채운다. 사람이 쓴 글이라고 표시된 것과 그 답만 읽는다. `kg chat write`를 처음 실행하기 전의 대화는 가져오지 않는다.
- 인터넷이 끊겼거나 사용 한도에 걸려 요약하지 못하면 10분, 30분, 2시간, 6시간으로 간격을 늘려 다시 시도하고, 이틀째부터는 하루에 한 번 시도한다. 실패한 대화와 읽지 못한 대화 파일은 `kg chat status`에 나온다.
- 대화 파일의 형식은 두 도구가 업데이트되면 바뀔 수 있다. 그때는 hook이 모은 글만 남고, 형식이 달라진 것을 알아채면 `kg chat status`에 알린다.

그 밖의 규칙은 이렇다.

- `원문`에는 내가 쓴 글을 그대로 옮기고, AI가 쓴 요약은 모두 `AI 제안`에 둔다. `내 기록`에는 내 말로 적을 학습 양식만 넣고 글은 쓰지 않는다. 기존 노트는 고치지 않고, 보탤 내용이 있으면 대화 노트에 링크와 함께 적는다.
- 모양이 정해진 비밀값만 가린다. 사람 이름이나 회사 내용은 걸러지지 않으므로, 남기면 안 되는 폴더는 `exclude`에 적고 남기면 안 되는 대화에는 `#기록안함`이라고 쓴다.
- `원문`이나 `AI 제안`을 직접 고친 노트와 지운 노트는 다시 건드리지 않는다.
- Claude와 ChatGPT의 웹, 모바일, 데스크톱 일반 채팅, Cowork, 클라우드에서 실행한 세션은 이 Mac의 hook을 실행하지 않아 기록되지 않는다.

바꿀 것이 있으면 `~/.knowledge-graph-client/chat.json`에 적는다. 적지 않은 것은 아래 값을 쓴다.

```json
{"folder": "Notes/Chats", "ai": "off", "exclude": [], "related": true, "review": true, "coach": true}
```

## 공개 글을 웹사이트에 올리기

`Notes/Publish/`의 원고만 Quartz 폴더의 `content/`와 GitHub Pages 저장소에 반영한다. `Notes/Publish/` 안의 폴더가 그대로 사이트의 폴더가 된다. 새 프로그램을 등록하지 않고, 대화를 정리하는 자동 실행이 1분마다 함께 확인한다. 웹페이지는 GitHub Actions가 만든다.

```bash
.venv/bin/kg publish                    # 공개될 글과 기다리는 글을 보고, 이 Mac의 Quartz 사본만 갱신한다
.venv/bin/kg publish --approve 글.md    # 사용자가 허락한 AI 원고를 공개 대상으로 표시한다
.venv/bin/kg publish --enable-auto      # 자동 반영을 켠다. 끌 때는 --disable-auto
```

- 직접 쓴 글(`authored_by: user`)은 `publish: true`이고 5분 동안 고치지 않았으면 다음 확인 때 올라간다. AI가 쓴 글(`authored_by: ai`)은 승인한 문안과 글자까지 같을 때만 올라간다.
- 기다리는 글은 전에 올린 판을 그대로 둔다. `publish: false`로 바꾸거나 파일을 지우면 사이트에서도 내린다. 저장소의 이전 커밋에는 남는다.
- `Notes/Publish/msa/saga/글.md`는 사이트의 `msa/saga/글`이 된다. 폴더와 이름이 같은 글(`msa/msa.md`)은 그 폴더의 첫 화면이 된다.
- 폴더를 정하지 않고 맨 위에 둔 글은 공개할 때 주제를 찾아 그 폴더로 파일을 옮긴다. AI를 부르지 않고 이미 있는 폴더와 등록한 개념(`ai: "external"`)의 이름만 견준다. 순서는 태그, 제목, `PART_OF`·`STUDIES`·`APPLIES` 링크, 본문에 두 번 이상 나온 이름, 그 밖의 링크, `domains`다.
- 개념의 폴더는 이름이 같은 폴더, 그 개념의 공개 글이 든 폴더, `PART_OF` 상위의 폴더, 대분류(`Dev`는 제외) 순으로 정한다. 모두 없으면 개념 이름으로 새 폴더를 만든다.
- 근거가 모자란 글은 맨 위에 그대로 두고 사이트에서는 `etc`에 보인다. 폴더에 든 글은 본문을 고쳐도 다시 옮기지 않는다. 직접 넣은 폴더도 바꾸지 않는다.
- 글을 다른 폴더로 옮기면 예전 주소가 새 주소로 이어진다. 글끼리 파일명으로 잇기 때문에 폴더가 달라도 파일명은 겹칠 수 없다.
- 올린 글과 지나온 경로는 저장소의 `.kg-publish.json`에 적는다. 여기에 없는 글은 직접 만든 글로 보고 고치거나 지우지 않는다.
- 제목, 설명, 태그, 날짜만 옮기고 다른 속성은 뺀다. 본문은 `%%주석%%`까지 그대로 공개 저장소에 올라간다. 이미지 파일은 옮기지 않는다.
- `ai: "off"`인 노트, 대화에서 온 노트, 로컬 경로나 비밀값 모양이 있는 원고가 있으면 아무것도 올리지 않고 이유를 알린다. 이름과 회사 내용은 걸러지지 않는다.
- 자동 반영은 처음에 꺼져 있다. 실패한 이유는 `kg publish`와 `~/Library/Logs/knowledge-graph/chat.log`에 나온다.

## 학습 현황과 코칭

`kg learning send`는 노트를 세어 [knowledge-graph-sync](https://github.com/Kiim-Miin-Su/knowledge-graph-sync) 서버로 보내고, 화면은 서버가 보여 준다. `kg service install`에 `--learning`을 붙이면 10분마다 확인해 달라졌을 때만 보내고, 달라진 것이 없어도 하루에 한 번은 보낸다. 서버가 꺼져 있으면 다음 차례에 그때의 결과를 새로 세어 보낸다.

### 서버로 보내는 것

| 보냄 | 보내지 않음 |
|---|---|
| 등록한 개념의 이름, 대분류, 목표인지 | 등록하지 않은 개념의 이름 |
| 노트와 AI 대화마다 날짜, 나온 개념, 설명과 실습을 남긴 개념 | 노트와 대화의 제목, 본문, 파일 이름, ID, 링크 |
| AI 대화의 도구 이름과 답을 얻지 못한 질문의 수 | 질문과 답의 글 |
| 코칭 노트의 제목과 `AI 제안`(이유, 할 일, 끝나는 기준), 진행한 날짜와 상태 | 코칭 노트의 `내 기록`에 적은 글 |

`sync: false`를 적은 노트는 세지도 않는다.

### 세는 방법

- **나온 개념** · `참조`에 이은 개념과, 제목, `keywords`, `원문`, `내 기록`에 이름이나 별칭이 나온 개념.
- **설명** · `내 말로 설명한 정의`, `내가 이해한 내용`, `내 말로 설명하면` 아래에 적은 것이 있을 때.
- **실습** · `직접 해 본 것과 결과`, `측정 결과와 단위`, `직접 해 본 것은`, `어떻게 풀었고 무엇으로 확인했나` 아래에 적은 것이 있을 때. 끝냈다고 적은 코칭도 실습이다.
- 설명과 실습은 제목에 나오거나 `STUDIES`, `APPLIES`로 이은 개념에만 센다. 소제목은 `내 기록`에서 찾고, 폰 메모만 `원문`에서도 찾는다. AI 대화는 세지 않는다. 템플릿에 처음부터 있던 안내 상자, 빈 표, 체크박스는 적은 것으로 보지 않는다.
- 날짜는 `class_date`, `created_on` 순으로 쓰고, 둘 다 없으면 파일을 마지막으로 고친 날로 본다.
- 목표는 내가 Vault의 `templates/goals.md`에 `- Kafka`처럼 개념 이름을 한 줄씩 적는다. 그 아래(`PART_OF`)의 개념도 목표가 된다.

### 코칭

1. **고르기** · 마지막 추천에서 한 주가 지났으면 프로그램이 규칙으로 후보를 5개까지 고르고, Claude Code(Sonnet)가 그중 하나와 할 일을 정한다. Claude에는 개념의 이름, 횟수, 상태와 지난 코칭의 결과만 준다. 숨긴(`ai`가 `external`이 아닌) 개념은 후보에서 빼고, 숨긴 노트는 AI 대화 노트만 횟수에 넣는다. 후보에 없는 주제를 고르면 버리고, 실패하면 6시간 뒤에 다시 한다.
2. **진행하기** · 추천 하나가 `Notes/Coaching/`의 노트 하나다. `내 기록`에 `- 2026-01-02 진행: 한 것`, `끝냄: 결과`, `건너뜀: 이유`를 직접 적거나 `kg learning log`, `done`, `skip`으로 적는다. AI 앱에서는 "코칭 끝냈어"처럼 말하면 AI가 `record_coaching`으로 적는다.
3. **한 주에 한 번 묻기** · 대화 기록 hook을 등록했으면, 코칭을 받거나 마지막으로 물은 지 한 주가 지난 날의 첫 대화에서 AI가 답을 마친 뒤 끝냈는지, 계속할지, 건너뛸지 묻는다. Claude Code와 Codex를 합쳐 한 번이다. 답하지 않으면 아무것도 적지 않는다. `chat.json`에 `"coach": false`라고 적으면 묻지 않는다.
4. **다음 추천** · 진행 중인 코칭이 있으면 끝내거나 건너뛸 때까지 새로 고르지 않는다. 끝내거나 건너뛰었으면 받은 지 한 주가 지난 때부터 새로 고르고, 두 주 동안 시작하지 않으면 `시작 안 함`으로 남기고 새로 고른다.

손으로 실행한 `kg learning send`는 AI를 부르지 않는다. 고르게 하려면 `--coach`를 붙인다.

## 폰 메모를 받을 때

- Notion의 `기록 유형`이 새 노트의 `kind`가 된다. 이미 받은 노트의 `kind`는 바꾸지 않는다.
- 자유롭게 쓴 메모로 만든 새 노트의 `내 기록`에는 그 종류의 양식을 넣는다. Notion 템플릿의 소제목 아래에 답을 적은 메모는 답이 이미 `원문`에 양식대로 있으므로 넣지 않는다. 답을 적기 전에 받아 양식을 넣었더라도, 폰에서 답을 적어 오면 글을 적지 않은 양식은 걷는다.
- Notion 템플릿의 소제목 중 답을 적지 않은 것은 빈 체크박스와 함께 뺀다.
- 노트마다 `원문` 구역만 바꾼다. `내 기록`에 적은 글, `참조`, `AI 제안`과 속성은 그대로 둔다.
- 제목은 Mac에서 고치지 않은 동안에만 폰을 따라간다.
- 다음 경우에는 파일을 건드리지 않고 `kg held`에 남긴다: `원문`을 직접 고친 노트, 지운 노트, `sync: false`인 노트, 형식이 깨진 노트.
- 받은 위치와 보류한 원문은 Vault 밖의 `~/.knowledge-graph-client/sync.sqlite`에 둔다.
- 기기 토큰은 macOS Keychain(`knowledge-graph` / `device-token`)이나 `KG_TOKEN`에서 읽는다. 서버 주소는 `KG_SERVER`로 바꾸며, 이 Mac 밖의 주소는 https만 쓸 수 있다.

## 자동 실행 (macOS)

로그인하면 서버와 `kg pull`이 함께 켜지게 한다. 터미널에서 켜 둔 서버가 있으면 먼저 `Ctrl+C`로 끈다.

```bash
.venv/bin/kg --vault "$HOME/내-vault" service install --server-dir "$HOME/knowledge-graph-sync 폴더"
```

| 명령 | 하는 일 |
|---|---|
| `.venv/bin/kg service status` | 켜져 있는지와 로그 위치를 보여준다. |
| `.venv/bin/kg service stop` | 서버, DB, `kg pull`을 끈다. 다음에 로그인하면 다시 켜진다. |
| `.venv/bin/kg service start` | 다시 켠다. |
| `.venv/bin/kg service uninstall` | 끄고 자동 실행도 해제한다. 노트와 DB는 지우지 않는다. |

- 서버가 다른 곳에 있고 SSH로만 접속할 수 있으면 `--server-dir` 대신 `--ssh 접속이름`을 붙인다. 로그인할 때 SSH 통로(`http://127.0.0.1:18080`)를 함께 켜고, 끊기면 다시 잇는다. 접속이름은 `~/.ssh/config`의 `Host`이고, 터미널에서 `ssh 접속이름`이 묻는 것 없이 접속돼야 한다. 손으로 실행하는 `kg pull`과 `kg learning`도 통로를 쓰게 하려면 셸 설정에 `export KG_SERVER=http://127.0.0.1:18080`을 적는다. 이 Mac의 서버로 돌아갈 때는 그 줄을 지우고 새 터미널에서 `--server-dir`로 다시 등록한다.
- 서버가 https 주소로 열려 있으면 둘 다 빼고 `KG_SERVER`를 지정한다.
- `--chat`과 `--learning`은 `install`을 다시 실행할 때도 붙인다. 뺀 작업은 해제된다.
- 등록할 때의 `PATH`와 `JAVA_HOME`을 `~/Library/LaunchAgents/dev.knowledgegraph.*.plist`에 적어 둔다. 폴더를 옮기거나 JDK, Node.js, `codex`의 위치를 바꾸면 `install`을 다시 실행한다. 토큰은 적지 않는다.
- 오류로 멈추면 자동으로 다시 켠다. 바로 또 멈추면 5분 간격(SSH 통로는 30초)으로 시도한다.

## 테스트

```bash
.venv/bin/python -m pytest
```

테스트에는 가짜 메모만 쓴다.
