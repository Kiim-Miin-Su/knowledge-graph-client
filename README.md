# knowledge-graph-client

Obsidian Vault의 Markdown 노트를 검사하고, 수집함에 적은 메모를 정해진 형식의 노트로 정리하는 로컬 도구다. 폰에서 Notion에 적은 메모는 [knowledge-graph-sync](https://github.com/Kiim-Miin-Su/knowledge-graph-sync) 서버에서 받아 온다. 스스로 AI를 부르지 않는다. AI 앱을 직접 연결했을 때만, 그 앱이 검색한 노트가 앱으로 전달된다.

## 설치

Python 3.9 이상이 필요하다.

```bash
python3 -m venv .venv
.venv/bin/pip install -U pip
.venv/bin/pip install -e '.[dev]'
git config core.hooksPath .githooks   # 커밋 전에 개인 노트와 토큰이 섞였는지 검사
export KG_VAULT="$HOME/내-vault"       # Local 또는 Sync 폴더가 들어 있는 곳
```

## 사용

| 명령 | 하는 일 |
|---|---|
| `.venv/bin/kg check` | `Local/`과 `Sync/`의 노트를 검사한다. 파일을 바꾸지 않는다. |
| `.venv/bin/kg intake` | 수집함(`Local/Inbox/`, `Sync/Inbox/`) 메모가 어떻게 바뀔지 보여준다. 저장하지 않는다. |
| `.venv/bin/kg intake --apply` | 원본을 백업하고 저장한다. 파일 위치와 이름은 그대로 둔다. |
| `.venv/bin/kg restore Local/Inbox/메모.md` | 정리하기 전 내용으로 되돌린다. |
| `.venv/bin/kg search 결제 취소` | 내 노트를 찾는다. `--exact`는 적은 그대로만, `--ai`는 AI 앱에 보이는 노트에서만 찾는다. |
| `.venv/bin/kg pull` | 서버가 모은 폰 메모를 `Sync/Inbox/`에 받는다. `--watch 30`을 붙이면 30초마다 되풀이한다. |
| `.venv/bin/kg held` | 자동으로 반영하지 않은 변경과 이유를 보여준다. `--take ID`는 받은 원문을 쓰고 `--drop ID`는 버린다. |

종료 코드는 정상 0, 오류나 보류가 있으면 1, 실행할 수 없으면 2다.

## 노트 형식

- 맨 위 YAML 속성: `schema_version`, `id`, `type`, `kind`, `domains`, `context_ids`, `aliases`, `ai`, `publication_candidate`
- 제목(`#`) 하나와 `## 원문`, `## 내 기록`, `## 참조`, `## AI 제안` 네 구역
- `type/kind`: `record/capture`, `record/study`, `record/decision`, `record/experiment`, `knowledge/concept`, `context/project`

형식 외에 중복 ID, 끊어지거나 여러 곳을 가리키는 링크, 잘못된 관계(`- STUDIES [[n-id|이름]]`)를 찾는다. 코드 안의 제목과 링크, AI 제안 구역의 링크는 세지 않는다.

## 지키는 것

- 이미 ID가 있는 파일은 고치지 않는다. 여러 번 실행해도 노트가 늘거나 ID가 바뀌지 않는다.
- 메모의 글자는 `원문`에 그대로 남는다. 구역과 겹치지 않도록 제목 단계만 내리고 앞뒤의 빈 줄을 뺀다.
- 원본은 Vault 밖(`~/.knowledge-graph-client/backups`)에 저장한다. 자동으로 지우지 않는다.
- 읽은 뒤 저장하기 전에 파일이 바뀌었으면 저장하지 않는다. 정리한 뒤 편집한 파일은 되돌리지 않는다.
- YAML이 깨졌거나 구역이 일부만 있는 메모는 추측하지 않고 이유와 함께 보류한다.
- 작성일을 추정하지 않으므로 `created_on`은 자동으로 채우지 않는다.

## 검색

- 직접 맞는 노트를 찾고, 거기서 링크를 두 단계까지 따라가 관련도 순으로 보여준다. 연결로 찾은 노트에는 지나온 길을 적는다.
- `AI 제안` 구역의 링크는 따라가지 않는다. 가리키는 노트가 없거나 여럿인 링크도 따라가지 않는다.
- 색인은 `~/.knowledge-graph-client/index.sqlite`에 둔다. 검색할 때마다 바뀐 노트만 다시 읽으며, 파일을 지워도 다시 만들어진다. 노트는 바꾸지 않는다.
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

**AI 앱이 찾은 노트의 내용은 그 앱의 회사로 전송된다.** 그래서 `Sync/`에 있고 속성이 `ai: "external"`인 노트만 보인다. `Local/`의 노트, `ai`가 `off`나 `local`인 노트, `sync: false`인 노트, 형식을 읽을 수 없는 노트는 보이지 않고 연결을 따라갈 때도 지나지 않는다. 폰에서 새로 받는 메모는 `external`로 만들어지며, 숨기려면 `off`로 바꾼다. AI 앱은 노트를 읽기만 한다.

## 폰 메모를 받을 때

- 노트마다 `원문` 구역만 바꾼다. `내 기록`, `참조`, `AI 제안`과 속성은 그대로 둔다.
- 제목은 Mac에서 고치지 않은 동안에만 폰을 따라간다.
- 다음 경우에는 파일을 건드리지 않고 `kg held`에 남긴다: `원문`을 직접 고친 노트, 지웠거나 `Local/`로 옮긴 노트, `sync: false`인 노트, 형식이 깨진 노트.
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

- 서버가 다른 곳에 있으면 `--server-dir`을 빼고 `KG_SERVER`를 지정한다. `kg pull`만 등록된다.
- 등록할 때의 `PATH`와 `JAVA_HOME`을 `~/Library/LaunchAgents/dev.knowledgegraph.*.plist`에 적어 둔다. 폴더를 옮기거나 JDK를 바꾸면 `install`을 다시 실행한다. 토큰은 적지 않는다.
- 오류로 멈추면 자동으로 다시 켠다. 바로 또 멈추면 5분 간격으로 시도한다.

## 테스트

```bash
.venv/bin/python -m pytest
```

테스트에는 가짜 메모만 쓴다.
