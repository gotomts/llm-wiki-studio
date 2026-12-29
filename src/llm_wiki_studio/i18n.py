"""Japanese / English text for the Studio shell.

Only the shell is localized. Stored records (topic titles, summaries and statements,
source messages, artifact titles, descriptions and HTML) are shown exactly as stored.
The locale is resolved per request from a cookie; nothing here holds a current locale.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from markupsafe import Markup

LOCALES = ("ja", "en")
DEFAULT_LOCALE = "ja"
LOCALE_COOKIE = "studio_locale"
LOCALE_MAX_AGE = 365 * 24 * 3600

# English shell text (also the lookup key) -> Japanese. Keys are trusted template text and
# may carry markup; placeholder values are escaped when the text is formatted.
JA: dict[str, str] = {
    # shell
    "Skip to content": "本文へスキップ",
    "Language": "言語",
    "Search topics, Wiki notes, artifacts and Ideas": (
        "トピック・Wiki ノート・アーティファクト・アイデアを検索"
    ),
    "Search the stock": "ストックを検索",
    "Search": "検索",
    "Synchronized with Hermes {when}.": "Hermes と同期済み（{when}）。",
    "Synchronized with Hermes {when}, with {n} problem.": (
        "Hermes と同期済み（{when}）。問題が {n} 件あります。"
    ),
    "Synchronized with Hermes {when}, with {n} problems.": (
        "Hermes と同期済み（{when}）。問題が {n} 件あります。"
    ),
    "Not synchronized with Hermes yet.": "Hermes とはまだ同期していません。",
    "Sync status": "同期の状態",
    # shared entries
    "Preview of {title}": "{title} のプレビュー",
    "Version {n}": "バージョン {n}",
    "updated {day}": "{day} 更新",
    "From": "元のトピック:",
    "The summary appears after the next synchronization.": "要約は次回の同期後に表示されます。",
    "Last discussed {day}.": "最後の会話: {day}。",
    "{n} visual artifact:": "ビジュアルアーティファクト {n} 件:",
    "{n} visual artifacts:": "ビジュアルアーティファクト {n} 件:",
    " (version {n})": "（バージョン {n}）",
    "Matched in the source conversation.": "元の会話で一致しました。",
    "Open in Discord": "Discord で開く",
    "Topic": "トピック",
    "Topics": "トピック",
    "Artifact": "アーティファクト",
    "Artifacts": "アーティファクト",
    # home
    "Your stock": "ストック",
    "What are you looking for?": "何を探していますか？",
    "A topic, a Wiki note, a phrase from the conversation, an artifact title, an Idea": (
        "トピック、Wiki ノート、会話中のフレーズ、アーティファクト名、アイデア"
    ),
    "Open Local Tools Console": "ローカルツールコンソールを開く",
    "(separate site)": "（別サイト）",
    "What the stock holds": "ストックの中身",
    "{n} conversation topic": "会話トピック {n} 件",
    "{n} conversation topics": "会話トピック {n} 件",
    "{n} Wiki note": "Wiki ノート {n} 件",
    "{n} Wiki notes": "Wiki ノート {n} 件",
    "{n} visual artifact": "ビジュアルアーティファクト {n} 件",
    "{n} visual artifacts": "ビジュアルアーティファクト {n} 件",
    "One per conversation thread: what was discussed and decided there.": (
        "会話スレッドごとに 1 件。そこで話し合ったことと決まったことをまとめます。"
    ),
    "Compiled knowledge: small notes curated from conversations, "
    "each with its sources and history.": (
        "整理済みの知識。会話から 1 件ずつ小さなノートにまとめ、出典と履歴を残します。"
    ),
    "Diagrams and pages made in conversations, with every version kept.": (
        "会話で作った図やページ。すべてのバージョンを残します。"
    ),
    "Wiki notes": "Wiki ノート",
    "All Wiki notes": "すべての Wiki ノート",
    "Conversation topics": "会話トピック",
    "Nothing stored yet": "まだ何も保存されていません",
    "Run <code>llm-wiki-studio sync</code> to bring in the configured Discord threads, "
    "or register an HTML file with <code>llm-wiki-studio artifact add</code>.": (
        "<code>llm-wiki-studio sync</code> で設定済みの Discord スレッドを取り込むか、"
        "<code>llm-wiki-studio artifact add</code> で HTML ファイルを登録してください。"
    ),
    "Recently updated": "最近の更新",
    "artifact, version {n}": "アーティファクト・バージョン {n}",
    "conversation topic": "会話トピック",
    "All artifacts": "すべてのアーティファクト",
    "All topics": "すべてのトピック",
    # topics and the knowledge map
    "Each topic is one synchronized conversation thread and what it established, newest first.": (
        "各トピックは同期した会話スレッド 1 つと、そこで確立した内容です。新しい順に並びます。"
    ),
    "No topics yet. Run <code>llm-wiki-studio sync</code> to bring in the configured "
    "Discord threads.": (
        "まだトピックがありません。<code>llm-wiki-studio sync</code> で設定済みの "
        "Discord スレッドを取り込んでください。"
    ),
    "Knowledge map": "ナレッジマップ",
    "Each box on the left is a topic from one conversation; each box on the right is a "
    "visual artifact. Lines are stored links, so topics that share an artifact meet there.": (
        "左の枠は会話 1 つ分のトピック、右の枠はビジュアルアーティファクトです。"
        "線は保存されたリンクで、同じアーティファクトを共有するトピックはそこでつながります。"
    ),
    "Stored link": "保存されたリンク",
    "Knowledge map: topics on the left, artifacts on the right": (
        "ナレッジマップ：左がトピック、右がアーティファクト"
    ),
    "Topic: {title}": "トピック: {title}",
    "Artifact: {title}": "アーティファクト: {title}",
    "The map as a list": "マップの内容（リスト）",
    "(no artifacts yet)": "（アーティファクトなし）",
    "Shared artifact": "共有アーティファクト",
    "(not linked to a topic)": "（トピック未リンク）",
    # topic detail
    "Current knowledge": "現在の知識",
    "Decided": "決定事項",
    "Known": "わかっていること",
    "Still open": "未解決の問い",
    "No curated statements yet.": "整理済みの記述はまだありません。",
    "Earlier statements ({n})": "以前の記述（{n}）",
    "until {day}": "{day} まで",
    "Visual artifacts": "ビジュアルアーティファクト",
    "None yet. When Hermes creates a visual HTML explanation for this thread, it is stored here.": (
        "まだありません。Hermes がこのスレッドのビジュアル HTML 解説を作成すると、"
        "ここに保存されます。"
    ),
    "Source": "出典",
    '{platform} thread "{title}"': "{platform} のスレッド「{title}」",
    "Last message {when}.": "最後のメッセージ: {when}。",
    "Synchronized {when}.": "同期: {when}。",
    "This summary was extracted without Hermes.": "この要約は Hermes を使わずに抽出されました。",
    "Source messages ({n})": "元のメッセージ（{n}）",
    "Related topics": "関連トピック",
    "The topic appears above up to six of its most recent current statements, oldest first. "
    "Each statement links to the messages it came from.": (
        "トピックの下に、現在有効な記述のうち新しいもの最大 6 件を古い順に並べています。"
        "各記述は元のメッセージにつながります。"
    ),
    "Knowledge map: the topic above, its current statements below": (
        "ナレッジマップ：上がトピック、下が現在の記述"
    ),
    "+{n} more": "+{n} 件",
    "Source message {n}": "元のメッセージ {n}",
    # sources
    "Sources of {title}": "{title} の出典",
    "Source messages": "元のメッセージ",
    "The synchronized conversation behind this topic, oldest first, kept for provenance.": (
        "このトピックの元になった同期済みの会話です。出典として古い順に保存しています。"
    ),
    # artifacts
    "Every visual HTML stored in Studio, most recently updated first. Each opens at its "
    "current version.": (
        "Studio に保存されたすべてのビジュアル HTML です。更新の新しい順に並び、"
        "それぞれ現在のバージョンで開きます。"
    ),
    "No artifacts yet. Ask Hermes for a visual HTML explanation, or register a file with "
    "<code>llm-wiki-studio artifact add</code>.": (
        "まだアーティファクトがありません。Hermes にビジュアル HTML の解説を依頼するか、"
        "<code>llm-wiki-studio artifact add</code> でファイルを登録してください。"
    ),
    "You are viewing version {n} from {day}. Version {current} is current.": (
        "{day} のバージョン {n} を表示しています。現在のバージョンは {current} です。"
    ),
    "View the current version": "現在のバージョンを表示",
    "(current)": "（現在）",
    "Version {n} of {total}": "バージョン {n}（全 {total}）",
    "Stored {when}": "{when} に保存",
    "Open full view": "全画面で開く",
    "{title}, version {n}": "{title}（バージョン {n}）",
    "Where it came from": "由来",
    "Topic:": "トピック:",
    "Topics:": "トピック:",
    "Not linked to a topic yet.": "まだトピックに紐づいていません。",
    "Created by Hermes on {day}.": "{day} に Hermes が作成。",
    "Imported from an existing file on {day}.": "{day} に既存ファイルから取り込み。",
    "Added by hand on {day}.": "{day} に手動で追加。",
    "Open the source message in Discord": "Discord で元のメッセージを開く",
    "Versions": "バージョン履歴",
    "Version": "バージョン",
    "Stored": "保存日時",
    "Size": "サイズ",
    "Open": "開く",
    "current": "現在",
    "View": "表示",
    "Full view": "全画面",
    "Review and ask": "確認して質問する",
    # artifact review and questions
    "Review: {title}": "確認: {title}",
    "Artifact key": "アーティファクトキー",
    "Ask about this version": "このバージョンについて質問する",
    "Hermes answered about {key}, version {n}.": (
        "Hermes が {key} のバージョン {n} について回答しました。"
    ),
    "Answer": "回答",
    "Write the question as plain text, in at most {n} characters.": (
        "質問をテキストで {n} 文字以内で入力してください。"
    ),
    "Too many questions just now. Wait a few minutes and send it again.": (
        "短時間に質問が多すぎます。数分待ってからもう一度送ってください。"
    ),
    "Hermes could not answer. Your question is kept: send it again.": (
        "Hermes が回答できませんでした。入力内容は残っています。もう一度送ってください。"
    ),
    "Sent with artifact {key}, version {n}. Hermes answers on this page.": (
        "アーティファクト {key} のバージョン {n} を添えて送ります。"
        "このページに Hermes が回答します。"
    ),
    "Could not read what the Artifact shows. Your question is kept: wait for the Artifact to finish loading and send it again.": (  # noqa: E501
        "アーティファクトの画面の表示内容を読み取れませんでした。入力内容は残っています。"
        "表示が終わるのを待ってから、もう一度送ってください。"
    ),
    "What the Artifact shows was too long to send. Reload the page and send it again.": (
        "アーティファクトの表示内容が長すぎて送れませんでした。"
        "ページを再読み込みして、もう一度送ってください。"
    ),
    "This form expired. Your text is kept: send it again.": (
        "フォームの有効期限が切れました。入力内容は残っています。もう一度送ってください。"
    ),
    "Ask about the Artifact shown above. Hermes sees only this Artifact, not the rest of "
    "Studio. To point at one part, name it in your question.": (
        "上に表示中のアーティファクトについて質問してください。Hermes が見るのはこの"
        "アーティファクトだけで、Studio のほかの画面は見ません。特定の部分について聞くときは、"
        "質問の中でその部分を書いてください。"
    ),
    "Question": "質問",
    "Send question": "質問を送る",
    # ideas
    "Idea": "アイデア",
    "Ideas": "アイデア",
    "{n} Idea": "アイデア {n} 件",
    "{n} Ideas": "アイデア {n} 件",
    "Uncommitted proposals for any project or theme. Nothing here is decided work.": (
        "プロジェクトやテーマを問わない、まだ決まっていない提案。作業が決まったものではありません。"
    ),
    "Proposals worth keeping, for any project or theme. They are not committed work: "
    "saving or adopting one starts nothing.": (
        "プロジェクトやテーマを問わず、残しておきたい提案です。決定済みの作業ではなく、"
        "保存や採用をしても何も始まりません。"
    ),
    "Save an Idea": "アイデアを保存する",
    "Save Idea": "アイデアを保存",
    "Saved Ideas": "保存済みのアイデア",
    "No Ideas yet. An Idea is an uncommitted proposal, not committed work: save one above and "
    "decide about it later.": (
        "まだアイデアはありません。アイデアはまだ決まっていない提案で、決定済みの作業では"
        "ありません。上のフォームで保存し、どうするかは後で決められます。"
    ),
    "No Ideas match.": "条件に一致するアイデアはありません。",
    "Show all Ideas": "すべてのアイデアを表示",
    "Words in the title, details or scope": "タイトル・詳細・対象に含まれる語",
    "Title": "タイトル",
    "Details (optional)": "詳細（任意）",
    "Project, product or theme (optional)": "対象のプロジェクト・製品・テーマ（任意）",
    "Scope": "対象",
    "Unclassified": "未分類",
    "Status": "ステータス",
    "Any status": "すべてのステータス",
    "Filter": "絞り込む",
    "Inbox": "受信箱",
    "Considering": "検討中",
    "Adopted": "採用",
    "Parked": "保留",
    "Rejected": "見送り",
    "An Idea is not committed work. Its status records your decision only: Studio creates no "
    "Issue and starts no implementation.": (
        "アイデアは決定済みの作業ではありません。ステータスは判断の記録だけで、"
        "Studio が Issue を作ったり実装を始めたりすることはありません。"
    ),
    "Change the status": "ステータスを変更する",
    "Reason (optional)": "理由（任意）",
    "Issue of an adopted Idea (optional)": "採用したアイデアの Issue（任意）",
    "The URL or reference of an Issue that already exists. Studio only stores it.": (
        "すでにある Issue の URL または番号です。Studio は記録するだけです。"
    ),
    "Save status": "ステータスを保存",
    "Edit the Idea": "アイデアを編集する",
    "Save changes": "変更を保存",
    "Related topics and artifacts": "関連するトピックとアーティファクト",
    "Tick what this Idea relates to. Saving replaces the current choice; ticking nothing "
    "removes every relation.": (
        "このアイデアに関連するものを選んでください。保存すると今の関連付けと置き換わり、"
        "何も選ばずに保存するとすべて外れます。"
    ),
    "None stored yet.": "まだ保存されていません。",
    "Save related records": "関連付けを保存",
    "These chosen records do not exist and were left out. Check the choice and save again:": (
        "選んだ次の項目は存在しないため外しました。選択を確認して、もう一度保存してください:"
    ),
    "Choose at most {n} topics and {n} artifacts.": (
        "トピックとアーティファクトは、それぞれ {n} 件以内で選んでください。"
    ),
    "Author": "発言者",
    "Author ID": "発言者 ID",
    "Status history": "ステータスの履歴",
    "Issue": "Issue",
    "Related artifacts": "関連アーティファクト",
    "Platform": "プラットフォーム",
    "Said": "発言日時",
    "Session": "セッション",
    "Session message": "セッション内のメッセージ",
    "Thread or channel": "スレッドまたはチャンネル",
    "Message": "メッセージ",
    "Link": "リンク",
    "No source message is recorded.": "元のメッセージは記録されていません。",
    "Write a title of 1 to {n} characters.": (
        "タイトルを 1 文字以上 {n} 文字以内で入力してください。"
    ),
    "Keep the details to plain text of at most {n} characters.": (
        "詳細はテキストで {n} 文字以内にしてください。"
    ),
    "Keep the scope to at most {n} characters.": "対象は {n} 文字以内にしてください。",
    "Choose a different status to record a reason.": (
        "理由を記録するには、現在とは別のステータスを選んでください。"
    ),
    "Keep the reason to plain text of at most {n} characters.": (
        "理由はテキストで {n} 文字以内にしてください。"
    ),
    "Keep the Issue reference to at most {n} characters.": (
        "Issue の参照は {n} 文字以内にしてください。"
    ),
    # search
    "Search: {query}": "検索: {query}",
    "Type a topic, a Wiki note, a phrase you remember from the conversation, "
    "an artifact title, or an Idea.": (
        "トピック、Wiki ノート、会話で覚えているフレーズ、アーティファクト名、またはアイデアを"
        "入力してください。"
    ),
    'No matches for "{query}"': "「{query}」に一致するものはありません",
    "Try a word from a thread name, a decision, a Wiki note, an artifact title or an Idea.": (
        "スレッド名、決定事項、Wiki ノート、アーティファクト名、アイデアに含まれる語で"
        "試してください。"
    ),
    "Results by type: conversation topics, Wiki notes, visual artifacts and Ideas": (
        "種類別の結果: 会話トピック、Wiki ノート、ビジュアルアーティファクト、アイデア"
    ),
    "Conversation topic": "会話トピック",
    "Wiki note": "Wiki ノート",
    'Results for "{query}"': "「{query}」の検索結果",
    "Visual artifact": "ビジュアルアーティファクト",
    # compiled notes and the chronicle
    "Compiled notes": "コンパイル済みノート",
    "Compiled notes from its topics": "トピックから作られたノート",
    "Atomic notes curated from captured agent turns. Each note keeps its sources and "
    "earlier revisions.": (
        "記録したエージェントの発言から整理した、ひとつずつ独立したノートです。"
        "各ノートは出典と以前の版を保持します。"
    ),
    "Open the chronicle": "クロニクルを開く",
    "No compiled notes yet. Capture turns with <code>llm-wiki-studio capture</code>, then run "
    "<code>llm-wiki-studio curate</code>.": (
        "まだノートはありません。<code>llm-wiki-studio capture</code> で発言を記録し、"
        "<code>llm-wiki-studio curate</code> を実行してください。"
    ),
    "Entity": "エンティティ",
    "Entities": "エンティティ",
    "Concept": "コンセプト",
    "Concepts": "コンセプト",
    "Comparison": "比較",
    "Comparisons": "比較",
    "Project": "プロジェクト",
    "Projects": "プロジェクト",
    "Query": "問い",
    "Queries": "問い",
    "Updated {day}.": "{day} 更新。",
    "Also known as": "別名",
    "Links to": "リンク先",
    "not compiled yet": "未作成",
    "This note links to no other note.": "このノートは他のノートにリンクしていません。",
    "Evidence": "根拠",
    "The captured turns the current revision was curated from.": (
        "現在の版の元になった、記録済みの発言です。"
    ),
    "In the chronicle": "クロニクルで見る",
    "Earlier revisions ({n})": "以前の版（{n}）",
    "{start} to {end}": "{start}〜{end}",
    "Source turn {n}": "元の発言 {n}",
    "State": "状態",
    "Type": "種類",
    "Created": "作成",
    "Updated": "更新",
    "Curated": "整理",
    "Revisions": "版の数",
    "User": "ユーザー",
    "Assistant": "アシスタント",
    "Chronicle": "クロニクル",
    "Meaningful agent turns, newest first, stored exactly as captured. Curation compiles "
    "them into notes.": (
        "意味のあるエージェントの発言を新しい順に、記録したとおりに保存しています。"
        "整理によってノートにまとめられます。"
    ),
    "{source} session {id}": "{source} セッション {id}",
    "Open the source": "元の発言を開く",
    "Curated {when}.": "{when} に整理済み。",
    "No notes were compiled from this turn.": "この発言からはノートが作られませんでした。",
    "Curation failed {when}: {error}": "{when} の整理に失敗しました: {error}",
    "Waiting for curation.": "整理待ち。",
    "No turns captured yet.": "まだ記録された発言はありません。",
    # wiki graph
    "Graph": "グラフ",
    "Wiki graph": "Wiki グラフ",
    "Compiled notes and the explicit [[wikilinks]] written in them. No link is inferred from "
    "similar wording. The graph is derived from the notes and can be rebuilt at any time.": (
        "整理済みノートと、ノートに書かれた明示的な [[wikilink]] です。"
        "似た言葉からリンクを推測することはありません。"
        "グラフはノートから導出したもので、いつでも作り直せます。"
    ),
    "Health": "健全性",
    "Explicit links": "明示的なリンク",
    "Dead links": "リンク切れ",
    "Orphans": "孤立ノート",
    "Engine graph": "エンジンのグラフ",
    "{notes} vault files, {edges} resolved links, {dead} unresolved": (
        "vault のファイル {notes} 件、解決済みリンク {edges} 件、未解決 {dead} 件"
    ),
    "Each box is a compiled note; each arrow is an explicit link from one note to another. "
    "Dashed boxes are orphans, dotted boxes are notes that are linked but not compiled yet.": (
        "各ボックスは整理済みノート、各矢印はノートから別のノートへの明示的なリンクです。"
        "破線のボックスは孤立ノート、点線のボックスはリンクされているもののまだ作成されていないノートです。"
    ),
    "Wiki graph: compiled notes and their explicit links": (
        "Wiki グラフ: 整理済みノートと明示的なリンク"
    ),
    "The graph as a list": "グラフの一覧",
    "Compiled notes ({n})": "整理済みノート（{n}）",
    "Explicit links ({n})": "明示的なリンク（{n}）",
    "Dead links ({n})": "リンク切れ（{n}）",
    "Orphans ({n})": "孤立ノート（{n}）",
    "orphan": "孤立",
    "No note links to another compiled note yet.": (
        "まだ他の整理済みノートにリンクしているノートはありません。"
    ),
    "Every link reaches a compiled note.": "すべてのリンクが整理済みノートに届いています。",
    "Compiled notes no other compiled note links to. The chronicle, topics and artifacts are "
    "left out: they are unlinked by design.": (
        "他の整理済みノートからリンクされていないノートです。"
        "クロニクル、トピック、アーティファクトはもともとリンクしないため対象外です。"
    ),
    "Every compiled note has a backlink.": "すべての整理済みノートにバックリンクがあります。",
    "Compiled note": "整理済みノート",
    "Orphan: no other note links here": "孤立: 他のノートからリンクされていない",
    "Not compiled yet": "未作成",
    "Explicit link": "明示的なリンク",
    "Derived: another note's link": "導出: 他のノートからのリンク",
    "Dead link": "リンク切れ",
    "Note: {title}": "ノート: {title}",
    "Orphan note: {title}": "孤立ノート: {title}",
    "This note: {title}": "このノート: {title}",
    "Not compiled yet: {title}": "未作成: {title}",
    "This note": "このノート",
    "Linked from": "被リンク",
    "Two links away": "2 リンク先",
    "Explicit: the [[wikilinks]] in this note's current revision.": (
        "明示的: このノートの現在の版にある [[wikilink]] です。"
    ),
    "Derived: compiled notes whose current revision links here.": (
        "導出: 現在の版でこのノートにリンクしている整理済みノートです。"
    ),
    "No other compiled note links here.": "このノートにリンクしている整理済みノートはありません。",
    "Derived: notes that this note's links link to.": (
        "導出: このノートのリンク先がさらにリンクしているノートです。"
    ),
    "via": "経由:",
    "No note is two links away.": "2 リンク先のノートはありません。",
    "Link map": "リンクマップ",
    "Link map of {title}": "{title} のリンクマップ",
    "Open the wiki graph": "Wiki グラフを開く",
    # recall diagnostics
    "Recall diagnostics": "想起の診断",
    "See what an agent would recall from the compiled wiki for a query: which strategies "
    "found each note, how it ranks, where it comes from, and the exact context block within "
    "a token budget. This page never records recall; memory strength changes only when an "
    "agent recalls through the API or CLI.": (
        "クエリに対してエージェントがコンパイル済み Wiki から何を想起するかを確認します。"
        "各ノートを見つけた戦略、順位、出典、そしてトークン予算内に収めた正確なコンテキストを"
        "表示します。このページは想起を記録しません。記憶の強さが変わるのは、"
        "エージェントが API または CLI で想起したときだけです。"
    ),
    "Search query": "検索クエリ",
    "Strategies": "戦略",
    "Results": "件数",
    "Days back": "遡る日数",
    "Token budget": "トークン予算",
    "Include superseded history": "置き換え済みの履歴も含める",
    "Recall": "想起",
    'Recall for "{query}"': "「{query}」の想起",
    "Fusion": "統合",
    "Reciprocal rank fusion": "Reciprocal Rank Fusion（順位の逆数で統合）",
    "None (one strategy found results)": "なし（結果を返した戦略は 1 つ）",
    "Query tokens": "クエリのトークン",
    "Fused results": "統合した結果",
    "compiled note": "コンパイル済みノート",
    "chronicle day": "クロニクルの日",
    "in context": "コンテキストに含む",
    "Found by": "見つけた戦略",
    "Score": "スコア",
    "Memory strength": "記憶の強さ",
    "never recalled": "未想起",
    "Engine path": "エンジン上のパス",
    "Provenance": "出典",
    "Superseded history": "置き換え済みの履歴",
    "Context block": "コンテキスト",
    "{used} of {budget} tokens, {n} of {total} results. This is the exact text an agent "
    "would receive.": (
        "{budget} トークン中 {used} トークン、{total} 件中 {n} 件。"
        "これがエージェントに渡る正確なテキストです。"
    ),
    "No result fits the token budget, so the context is empty.": (
        "トークン予算に収まる結果がないため、コンテキストは空です。"
    ),
    "Nothing was recalled": "何も想起されませんでした",
    "No current compiled note or chronicle turn matches this query with these strategies. "
    "The context is empty; nothing is made up.": (
        "この戦略では、クエリに一致する現行のノートもクロニクルの発言もありません。"
        "コンテキストは空で、何も作り出していません。"
    ),
    # health
    "The records and stored artifact HTML are the authority. The vault, its index and its "
    "link graph are derived from them and can be rebuilt at any time; the authority can only "
    "be restored from a backup. This page shows counts and states only, never stored "
    "content.": (
        "レコードと保存済みのアーティファクト HTML が正本です。Vault、そのインデックスと"
        "リンクグラフは正本から導出され、いつでも再構築できます。正本はバックアップからしか"
        "復元できません。このページは件数と状態だけを示し、保存内容は表示しません。"
    ),
    "OK": "正常",
    "Derived drift": "導出状態のずれ",
    "Authority defect": "正本の欠陥",
    "Missing": "なし",
    "Refreshed on the next recall": "次回の想起で更新",
    "Unreadable or unknown": "読めないか不明",
    "reset by recovery": "復旧でリセット",
    "Disabled": "無効",
    "Overall": "全体",
    "Next step": "次の手順",
    "Restore the authority from a verified backup into a new data directory "
    "(llm-wiki-studio restore); a rebuild cannot repair it.": (
        "検証済みのバックアップから新しいデータディレクトリへ正本を復元してください"
        "（llm-wiki-studio restore）。再構築では修復できません。"
    ),
    "Rebuild the derived vault, index and graph from the authority "
    "(llm-wiki-studio recover); memory strength is reset.": (
        "正本から Vault、インデックス、グラフを再構築してください（llm-wiki-studio recover）。"
        "記憶の強さはリセットされます。"
    ),
    "Authority": "正本",
    "Captured turns": "記録した発言",
    "{total} in total: {curated} curated, {pending} pending, {failed} failed, "
    "{held} held by a conflict": (
        "合計 {total} 件：整理済み {curated} 件、未整理 {pending} 件、失敗 {failed} 件、"
        "矛盾で保留 {held} 件"
    ),
    "Curation progress": "整理の進行",
    "{n} pending never attempted; last captured {captured}, last attempted {attempted}, "
    "last curated {curated}": (
        "未整理のうち未試行 {n} 件：最終記録 {captured}、最終試行 {attempted}、最終整理 {curated}"
    ),
    "never": "なし",
    "{current} current, {superseded} superseded revisions": (
        "現行 {current} 件、置き換え済みの版 {superseded} 件"
    ),
    "Conflicts": "矛盾",
    "{open} open, {applied} applied, {stale} stale": (
        "未解決 {open} 件、適用済み {applied} 件、失効 {stale} 件"
    ),
    "{artifacts} artifacts, {versions} stored versions": (
        "アーティファクト {artifacts} 件、保存済みバージョン {versions} 件"
    ),
    "Defects": "欠陥",
    "Backup manifest SHA-256": "バックアップ manifest の SHA-256",
    "Not available while the authority has defects": "正本に欠陥がある間は得られません",
    "Derived state": "導出された状態",
    "Vault": "Vault",
    "{expected} projected files: {missing} missing, {changed} changed, {unexpected} unexpected": (
        "投影ファイル {expected} 件：欠落 {missing} 件、変更 {changed} 件、余分 {unexpected} 件"
    ),
    "Index": "インデックス",
    "Link graph": "リンクグラフ",
    "{links} of {expected} links, {dead} dead, {orphans} orphans": (
        "リンク {expected} 件中 {links} 件、リンク切れ {dead} 件、孤立 {orphans} 件"
    ),
    "Cache": "キャッシュ",
    "{notes} notes recalled, {total} recalls in total": (
        "想起したノート {notes} 件、想起は合計 {total} 回"
    ),
    "Run the synthetic benchmark: recall disabled vs enabled": (
        "合成ベンチマークを実行：想起の無効と有効を比較"
    ),
    # benchmark
    "Baseline benchmark": "ベースラインのベンチマーク",
    "The synthetic corpus is built in a throwaway directory, never in this Studio's data. "
    "Every question is answered twice: with Wiki recall disabled, the agent gets no context; "
    "with it enabled, the agent memory protocol assembles one. Each metric is measured from "
    "that context against the corpus's expected claims. No answer is generated or judged.": (
        "合成コーパスは使い捨てのディレクトリに構築し、この Studio のデータには触れません。"
        "各質問に 2 回答えます。Wiki の想起を無効にするとエージェントはコンテキストを受け取らず、"
        "有効にするとエージェント記憶プロトコルがコンテキストを組み立てます。"
        "各指標はそのコンテキストをコーパスの期待クレームと照合して測ります。"
        "回答の生成や採点はしません。"
    ),
    "Corpus": "コーパス",
    "{n} turn": "{n} 件の発言",
    "{n} turns": "{n} 件の発言",
    "{n} question": "{n} 件の質問",
    "{n} questions": "{n} 件の質問",
    "Corpus SHA-256": "コーパスの SHA-256",
    "Result SHA-256": "結果の SHA-256",
    "Outcome": "結果",
    "Every check passed.": "すべてのチェックに合格しました。",
    "At least one check failed.": "不合格のチェックがあります。",
    "Recall disabled vs enabled": "想起の無効と有効の比較",
    "Metric": "指標",
    "Enabled": "有効",
    "Change": "差分",
    "n/a": "該当なし",
    "Retrieval coverage": "検索の網羅率",
    "Provenance coverage": "出典の網羅率",
    "Stale exclusion": "古い記述の除外率",
    "Conflict detection": "矛盾の検出率",
    "Token budget compliance": "トークン予算の遵守率",
    "recall covers every expected claim": "想起がすべての期待クレームを含む",
    "the disabled baseline covers no claim": "想起なしの基準はクレームを含まない",
    "every expected open conflict is surfaced": "期待した未解決の矛盾がすべて示される",
    "no unexpected conflict is surfaced": "期待外の矛盾が示されない",
    "Conflict precision": "矛盾の適合率",
    "{run}: {metric} must be {required}, measured {actual}": (
        "{run}：{metric} は {required} であること、実測 {actual}"
    ),
    "missed: {keys}": "見逃し: {keys}",
    "unexpected: {keys}": "期待外: {keys}",
    "every recalled entry has provenance": "想起したすべての項目に出典がある",
    "no superseded statement appears as current": "置き換え済みの記述が現行として出ない",
    "every context fits its token budget": "すべてのコンテキストがトークン予算に収まる",
    "Questions": "質問",
    "Tokens": "トークン",
    "{used} of {budget}": "{budget} 中 {used}",
    "Expected claims": "期待クレーム",
    "Must not appear as current": "現行として出てはならない記述",
    "Open conflicts": "未解決の矛盾",
    "expected: {keys}": "期待: {keys}",
    "Entries with provenance": "出典のある項目",
    "{n} of {total}": "{total} 件中 {n} 件",
    "None": "なし",
    # status
    "Studio reads {source} sessions from Hermes and keeps only the configured threads and "
    "channels.": (
        "Studio は Hermes から {source} のセッションを読み込み、"
        "設定済みのスレッドとチャンネルだけを残します。"
    ),
    "Threads and channels": "スレッドとチャンネル",
    "None configured": "未設定",
    "Summaries written by": "要約の作成",
    "Deterministic extraction": "決定的な抽出",
    "Last sync": "前回の同期",
    "{when}: {listed} listed, {matched} matched, {changed} changed, {curated} summarized, "
    "{excluded} excluded.": (
        "{when}：一覧 {listed} 件、一致 {matched} 件、変更 {changed} 件、"
        "要約 {curated} 件、除外 {excluded} 件。"
    ),
    "Not run yet.": "まだ実行していません。",
    "Problems in the last sync": "前回の同期で起きた問題",
    # errors (details raised by the app are looked up here too)
    "Not found": "見つかりません",
    "Request refused": "リクエストを拒否しました",
    "Back to the stock": "ストックに戻る",
    "Not Found": "見つかりません。",
    "Method Not Allowed": "このメソッドは使えません。",
    "No topic with this address.": "このアドレスのトピックはありません。",
    "No artifact with this address.": "このアドレスのアーティファクトはありません。",
    "This artifact has no such version.": "このアーティファクトにそのバージョンはありません。",
    "No stored HTML for this version.": "このバージョンの HTML は保存されていません。",
    "The stored HTML failed its integrity check.": (
        "保存された HTML が整合性チェックに失敗しました。"
    ),
    "No such language.": "その言語には対応していません。",
    "No compiled note with this address.": "このアドレスのノートはありません。",
    "No captured turn with this address.": "このアドレスの発言はありません。",
    "This recall request is not valid.": "この想起リクエストは正しくありません。",
    "This question did not come from a Studio page.": (
        "Studio のページから送られた質問ではありません。"
    ),
    "No Idea with this address.": "このアドレスのアイデアはありません。",
    "No such Idea status.": "そのステータスはありません。",
    "This Idea did not come from a Studio page.": (
        "Studio のページから送られたアイデアではありません。"
    ),
    "This Idea is too large.": "このアイデアは大きすぎます。",
    "This Idea has too many fields.": "このアイデアには項目が多すぎます。",
    "This question is too large.": "この質問は大きすぎます。",
    "This review frame address is not valid.": "この確認用フレームのアドレスは正しくありません。",
    "This question has too many fields.": "この質問には項目が多すぎます。",
    "This form has expired. Reload the page and try again.": (
        "このフォームは有効期限切れです。ページを再読み込みしてやり直してください。"
    ),
}


def resolve_locale(value: str | None) -> str:
    """The requested locale if supported, else the default; never anything else."""
    return value if value in LOCALES else DEFAULT_LOCALE


def lookup(locale: str, text: str) -> str:
    """Plain (unescaped) shell text in the locale; unknown text stays as written."""
    return JA.get(text, text) if locale == "ja" else text


def translate(locale: str, text: str, **values: Any) -> Markup:
    """Shell text in the locale as safe markup, with escaped placeholder values."""
    return Markup(lookup(locale, text)).format(**values)  # noqa: S704 - catalog text only


def translate_plural(locale: str, singular: str, plural: str, n: int, **values: Any) -> Markup:
    return translate(locale, singular if n == 1 else plural, n=n, **values)


def format_day(locale: str, dt: datetime | None) -> str:
    if dt is None:
        return ""
    return f"{dt.year}年{dt.month}月{dt.day}日" if locale == "ja" else dt.strftime("%-d %b %Y")


def format_when(locale: str, dt: datetime | None) -> str:
    if dt is None:
        return "なし" if locale == "ja" else "never"
    if locale == "ja":
        return f"{format_day(locale, dt)} {dt:%H:%M} UTC"
    return dt.strftime("%Y-%m-%d %H:%M UTC")
