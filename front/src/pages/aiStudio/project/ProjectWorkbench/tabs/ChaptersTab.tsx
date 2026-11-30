import { useUiText } from '../../../../../uiText'
import { useEffect, useRef, useState } from 'react'
import { Alert, Button, Empty, Input, InputNumber, Modal, Popconfirm, Space, Table, Typography, message } from 'antd'
import { PlusOutlined } from '@ant-design/icons'
import { flushSync } from 'react-dom'
import { useLocation, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { StudioChaptersService } from '../../../../../services/generated'
import { useChapters, newId } from '../hooks/useProjectData'
import { ChapterRawTextEditorDrawer, type ChapterDraft } from '../../../chapter/components/ChapterRawTextEditorDrawer'
import { chapterAction, chapterActionLocation, chapterLocation, readChapterBrowse, saveChapterBrowse, workbenchManagementLocation } from '../../../directing/chapterNavigation'
import { WorkspaceDrafts } from '../../../directing/WorkspaceDrafts'
import { chapterProduction } from '../../chapterProduction'
import { ProjectContentToolbar } from '../ProjectContentToolbar'
import '../project-production.css'
import '../../../directing/workspace.css'

/** 章节表格负责章节管理和正文编辑，场次操作进入独立管理页。 */
const labelOf = (key: string) => ({ character: '角色', scene: '场景', prop: '道具', costume: '服装' } as Record<string, string>)[key] || key

export function ChaptersTab() {
  const { projectId = '' } = useParams()
  return <WorkspaceDrafts><ChaptersContent key={projectId} /></WorkspaceDrafts>
}

function ChaptersContent() {
  const uiText = useUiText()
  const { projectId = '' } = useParams()
  const navigate = useNavigate()
  const { state, key: locationKey } = useLocation()
  const [params, setParams] = useSearchParams()
  const [page, setPage] = useState(() => readChapterBrowse(projectId).page || 1)
  const [query, setQuery] = useState(() => readChapterBrowse(projectId).query || '')
  const { chapters, loading, total, totalKnown, error, refresh } = useChapters(projectId, { page, pageSize: 10, query })
  const [creating, setCreating] = useState(false)
  // AI 起草：主题 -> 大语言模型出原文 -> 直接建章节
  const [aiOpen, setAiOpen] = useState(false)
  const [aiTopic, setAiTopic] = useState('')
  const [aiStyle, setAiStyle] = useState('')
  const [aiWords, setAiWords] = useState(1200)
  const [aiBusy, setAiBusy] = useState(false)
  const [extracting, setExtracting] = useState<string>('')
  const [scenePlan, setScenePlan] = useState<{ chapterId: string; chapterTitle: string; scenes: any[] } | null>(null)
  const editingId = params.get('edit') || undefined
  const root = useRef<HTMLDivElement>(null)
  const trigger = useRef<HTMLElement | null>(null)
  const lastEditing = useRef(editingId)
  useEffect(() => {
    if (lastEditing.current && !editingId) restoreFocus()
    lastEditing.current = editingId
  }, [editingId])
  useEffect(() => {
    if (loading || !root.current) return
    let element = root.current.parentElement
    while (element && !['auto', 'scroll'].includes(getComputedStyle(element).overflowY)) element = element.parentElement
    if (!element) return
    const scroll = element
    scroll.scrollTop = readChapterBrowse(projectId).top || 0
    const save = () => saveChapterBrowse(projectId, '', { top: scroll.scrollTop })
    scroll.addEventListener('scroll', save)
    return () => scroll.removeEventListener('scroll', save)
  }, [projectId, loading, page, query])
  const returnedChapter = typeof state?.chapterReturn === 'string' ? state.chapterReturn : undefined
  const focusedReturn = useRef<string>()
  const [offPageChapter, setOffPageChapter] = useState<{ id: string; title: string }>()
  const returnIsListed = chapters.some(chapter => chapter.id === returnedChapter)
  const showOffPageChapter = !loading && !returnIsListed && offPageChapter?.id === returnedChapter && offPageChapter
  useEffect(() => {
    if (loading || !returnedChapter || returnIsListed || focusedReturn.current === locationKey) return
    const request = StudioChaptersService.getChapterApiV1StudioChaptersChapterIdGet({ chapterId: returnedChapter })
    void request.then(({ data }) => {
      if (data?.project_id === projectId) setOffPageChapter({ id: data.id, title: data.title })
    }).catch(() => { /* The chapter list remains usable if the return target is unavailable. */ })
    return () => request.cancel()
  }, [loading, projectId, returnedChapter, returnIsListed, locationKey])
  useEffect(() => {
    if (loading || !returnedChapter || !root.current || focusedReturn.current === locationKey) return
    const button = Array.from(root.current.querySelectorAll<HTMLButtonElement>('button[data-chapter-workbench]'))
      .find(item => item.dataset.chapterWorkbench === returnedChapter)
    if (!button) return
    focusedReturn.current = locationKey
    if (!root.current.contains(document.activeElement)) button.focus()
  }, [loading, returnedChapter, returnIsListed, showOffPageChapter, locationKey])
  useEffect(() => {
    if (params.get('create') === '1') {
      setCreating(true)
      setParams(previous => { const next = new URLSearchParams(previous); next.delete('create'); return next }, { replace: true })
    }
  }, [params, setParams])
  const openEditor = (id: string) => {
    trigger.current = document.activeElement as HTMLElement
    navigate(`${chapterLocation(projectId)}&edit=${encodeURIComponent(id)}`)
  }
  const openAction = (chapter: { id: string; rawText?: string; sequenceCount?: number }) => {
    trigger.current = document.activeElement as HTMLElement
    navigate(chapterActionLocation(projectId, chapter.id, chapterAction(chapter).target))
  }
  const openManagement = (id: string) => navigate(workbenchManagementLocation(projectId, id))
  const closeEditor = () => setParams(previous => {
    const next = new URLSearchParams(previous)
    for (const key of ['chapter', 'sequence', 'panel', 'edit', 'mode']) next.delete(key)
    return next
  }, { replace: true })
  const restoreFocus = () => {
    if (trigger.current?.isConnected) trigger.current.focus({ preventScroll: true })
    else root.current?.querySelector<HTMLInputElement>('input[data-chapter-search]')?.focus({ preventScroll: true })
  }
  /** 分页列表不能推算最后一章序号；沿现有接口按序号倒序读取一条。 */
  const create = async (draft: ChapterDraft, enter: boolean) => {
    const last = await StudioChaptersService.listChaptersApiV1StudioChaptersGet({ projectId, page: 1, pageSize: 1, order: 'index', isDesc: true })
    if (!last.data) throw new Error(uiText("章节顺序读取失败，请重试"))
    const id = newId('c')
    await StudioChaptersService.createChapterApiV1StudioChaptersPost({ requestBody: {
      ...draft, id, project_id: projectId, index: (last.data.items[0]?.index || 0) + 1, summary: '', status: 'draft',
    } })
    flushSync(() => setCreating(false))
    void refresh()
    if (enter) {
      navigate(draft.raw_text?.trim()
        ? workbenchManagementLocation(projectId, id, undefined, 'division')
        : `${chapterLocation(projectId)}&edit=${id}`)
    }
  }
  /** 一键从原文抽取角色/场景/道具/服装并建到资产库。 */
  const extractAssets = async (chapter: { id: string; title: string }) => {
    setExtracting(chapter.id)
    try {
      const resp = await fetch(`/api/v1/studio/ai-assets/chapters/${encodeURIComponent(chapter.id)}/extract`, {
        method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({}),
      })
      const body = await resp.json().catch(() => null)
      if (!resp.ok) throw new Error(body?.message || body?.detail || `HTTP ${resp.status}`)
      const counts = body?.data?.counts || {}
      const skipped = (body?.data?.created || []).filter((item: any) => item.skipped).length
      const summary = Object.entries(counts).map(([k, v]) => `${labelOf(k)} ${v}`).join(' · ')
      message.success(uiText("已创建：{{summary}}{{skip}}", {
        summary: summary || uiText("无新增"),
        skip: skipped ? uiText("（跳过 {{n}} 条重复）", { n: skipped }) : '',
      }))
      const scenes = body?.data?.scenes || []
      if (scenes.length) setScenePlan({ chapterId: chapter.id, chapterTitle: chapter.title, scenes })
    } catch (err: any) {
      message.error(uiText("提取失败：{{msg}}", { msg: String(err?.message || err) }))
    } finally {
      setExtracting('')
    }
  }

  /** 删除章节：有场次时二次确认并强制级联删除。 */
  const removeChapter = async (chapter: { id: string; title: string; sequenceCount?: number }) => {
    try {
      const force = (chapter.sequenceCount || 0) > 0
      const resp = await fetch(`/api/v1/studio/chapters/${encodeURIComponent(chapter.id)}?force=${force}`,
        { method: 'DELETE', credentials: 'same-origin' })
      if (!resp.ok) {
        const body = await resp.json().catch(() => null)
        throw new Error(body?.message || body?.detail || `HTTP ${resp.status}`)
      }
      message.success(uiText("已删除章节"))
      void refresh()
    } catch (err: any) {
      message.error(uiText("删除失败：{{msg}}", { msg: String(err?.message || err) }))
    }
  }

  /** AI 起草：拿主题让大语言模型写原文，然后直接建章节并进入场次划分。 */
  const createWithAi = async () => {
    if (!aiTopic.trim()) { message.warning(uiText("先写一个主题或梗概")); return }
    setAiBusy(true)
    try {
      const resp = await fetch('/api/v1/studio/chapters/ai-draft', {
        method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ topic: aiTopic.trim(), style: aiStyle.trim(), target_words: aiWords }),
      })
      const body = await resp.json().catch(() => null)
      if (!resp.ok) throw new Error(body?.message || body?.detail || `HTTP ${resp.status}`)
      const text: string = body?.data?.text || ''
      if (!text) throw new Error(uiText("模型没有返回内容"))
      const last = await StudioChaptersService.listChaptersApiV1StudioChaptersGet({ projectId, page: 1, pageSize: 1, order: 'index', isDesc: true })
      const id = newId('c')
      const title = (aiTopic.trim().slice(0, 18) || uiText("未命名章节"))
      await StudioChaptersService.createChapterApiV1StudioChaptersPost({ requestBody: {
        id, project_id: projectId, index: (last.data?.items[0]?.index || 0) + 1,
        title, raw_text: text, condensed_text: '', summary: '', status: 'draft',
      } })
      message.success(uiText("已生成章节原文（{{n}} 字）", { n: text.length }))
      setAiOpen(false); setAiTopic(''); setAiStyle('')
      void refresh()
      navigate(workbenchManagementLocation(projectId, id, undefined, 'division'))
    } catch (err: any) {
      message.error(uiText("生成失败：{{msg}}", { msg: String(err?.message || err) }))
    } finally {
      setAiBusy(false)
    }
  }

  const changePage = (nextPage: number, nextQuery = query) => {
    saveChapterBrowse(projectId, '', { page: nextPage, query: nextQuery, top: 0 })
    setPage(nextPage); setQuery(nextQuery)
  }
  return <div ref={root} className="project-chapter-list">
    <ProjectContentToolbar>
      <div className="project-content-toolbar-leading">
        <h1 className="app-page-title">{uiText("章节场次")}</h1>
        <span className="project-toolbar-count">{loading || error || !totalKnown ? uiText("数量未确认") : uiText("共 {{total}} 章", { total })}</span>
        <Input.Search data-chapter-search aria-label={uiText("搜索章节")} placeholder={uiText("搜索章节标题或摘要")} allowClear value={query}
          onChange={event => changePage(1, event.target.value)} />
      </div>
      <Space>
        <Button onClick={() => setAiOpen(true)}>{uiText("AI 起草章节")}</Button>
        <Button type="primary" icon={<PlusOutlined />} onClick={event => { trigger.current = event.currentTarget; setCreating(true) }}>{uiText("新建章节")}</Button>
      </Space>
    </ProjectContentToolbar>
    <div className="project-production-surface">
      {showOffPageChapter && <Alert type="info" message={uiText("返回章节：{{title}}", { title: showOffPageChapter.title })} action={<Space wrap>
        <Button onClick={() => openEditor(showOffPageChapter.id)}>{uiText("编辑章节")}</Button>
        <Button data-chapter-workbench={showOffPageChapter.id} onClick={() => openManagement(showOffPageChapter.id)}>{uiText("工作台管理")}</Button>
      </Space>} />}
      {error ? <Alert type="error" showIcon message={error} action={<Button onClick={() => void refresh()}>{uiText("重试")}</Button>} />
        : <Table rowKey="id" className="chapter-table" dataSource={chapters} loading={loading}
          pagination={{ current: page, pageSize: 10, total, showSizeChanger: false, onChange: next => changePage(next) }}
          locale={{ emptyText: <Empty description={query ? uiText("没有匹配的章节") : uiText("添加第一章，开始划分场次")} /> }} columns={[
            { title: uiText("章节名称"), key: 'title', width: '38%', render: (_, chapter) => {
              const production = chapterProduction(chapter)
              return <div className="chapter-list-production">
                <Button type="link" className="chapter-title-link" aria-label={uiText("{{index}}. {{title}} · 编辑章节", { index: chapter.index, title: chapter.title })} onClick={() => openEditor(chapter.id)}>{chapter.index}. {chapter.title}</Button>
                <div className="chapter-list-state">
                  <span className="chapter-production-state" data-tone={production.tone}>{production.state}</span>
                </div>
              </div>
            } },
            { title: uiText("原文预览"), key: 'preview', responsive: ['lg'], render: (_, chapter) => <p className="chapter-table-preview">{chapter.rawText || uiText("未填写原文")}</p> },
            { title: uiText("原文字数"), key: 'words', width: 100, responsive: ['md'], render: (_, chapter) => chapter.rawText?.length ?? 0 },
            { title: uiText("场次数量"), key: 'count', width: 100, render: (_, chapter) => chapter.sequenceCount === undefined ? '—' : uiText("{{count}} 场", { count: chapter.sequenceCount }) },
            { title: uiText("操作"), key: 'actions', width: 200, render: (_, chapter) => {
              const action = chapterAction(chapter)
              return <Space size={8} wrap>
                {action.target === 'edit' && <Button type="link" onClick={() => openEditor(chapter.id)}>{uiText("编辑原文")}</Button>}
                <Button type="link" data-chapter-workbench={chapter.id}
                  onClick={() => action.target === 'source' ? openAction(chapter) : openManagement(chapter.id)}>
                  {action.target === 'source' ? uiText("划分场次") : uiText("工作台管理")}
                </Button>
                <Button type="link" loading={extracting === chapter.id} onClick={() => extractAssets(chapter)}>
                  {uiText("提取资产")}
                </Button>
                <Popconfirm
                  title={uiText("删除章节「{{title}}」？", { title: chapter.title })}
                  description={(chapter.sequenceCount || 0) > 0
                    ? uiText("该章节有 {{n}} 个场次，将连同场次一起删除，不可恢复", { n: chapter.sequenceCount })
                    : uiText("删除后不可恢复")}
                  okText={uiText("删除")} cancelText={uiText("取消")} okButtonProps={{ danger: true }}
                  onConfirm={() => removeChapter(chapter)}
                >
                  <Button type="link" danger>{uiText("删除")}</Button>
                </Popconfirm>
              </Space>
            } },
          ]} />}
    </div>
    <Modal
      open={!!scenePlan}
      title={uiText("场次划分建议 · {{title}}", { title: scenePlan?.chapterTitle || '' })}
      okText={uiText("去划分场次")}
      cancelText={uiText("稍后")}
      width={720}
      onOk={() => { if (scenePlan) { const id = scenePlan.chapterId; setScenePlan(null); navigate(workbenchManagementLocation(projectId, id, undefined, 'division')) } }}
      onCancel={() => setScenePlan(null)}
    >
      <Table size="small" rowKey="index" pagination={false} dataSource={scenePlan?.scenes || []} columns={[
        { title: '#', dataIndex: 'index', width: 46 },
        { title: uiText("场次"), dataIndex: 'title', width: 150 },
        { title: uiText("剧情"), dataIndex: 'summary', ellipsis: true },
        { title: uiText("人物"), dataIndex: 'characters', width: 150, render: (v: string[]) => (v || []).join('、') },
        { title: uiText("地点"), dataIndex: 'location', width: 130 },
        { title: uiText("秒"), dataIndex: 'estimated_seconds', width: 56 },
      ]} />
      <Typography.Paragraph type="secondary" style={{ marginTop: 8 }}>
        {uiText("AI 只是给建议；点「去划分场次」在划分页里确认后才会真正生成场次。")}
      </Typography.Paragraph>
    </Modal>
    <Modal
      open={aiOpen}
      title={uiText("AI 起草章节")}
      okText={uiText("生成并创建")}
      cancelText={uiText("取消")}
      confirmLoading={aiBusy}
      onOk={createWithAi}
      onCancel={() => setAiOpen(false)}
    >
      <Space direction="vertical" style={{ width: '100%' }}>
        <Typography.Text type="secondary">
          {uiText("说出主题或梗概，大语言模型会写出原文；生成后自动建章并进入场次划分。")}
        </Typography.Text>
        <Input.TextArea rows={4} value={aiTopic} onChange={e => setAiTopic(e.target.value)}
          placeholder={uiText("例如：暴雨夜，女主在车站等一个不会来的人，却等到了十年前失踪的哥哥")} />
        <Space>
          <Input value={aiStyle} onChange={e => setAiStyle(e.target.value)} placeholder={uiText("风格（可选）：都市悬疑 / 古装 / 治愈")} style={{ width: 320 }} />
          <InputNumber min={300} max={6000} step={200} value={aiWords} onChange={v => setAiWords(Number(v) || 1200)} addonAfter={uiText("字")} />
        </Space>
      </Space>
    </Modal>
    {editingId && <ChapterRawTextEditorDrawer key={editingId} open chapterId={editingId} projectId={projectId} onClose={closeEditor}
      onReviewSequences={() => navigate(workbenchManagementLocation(projectId, editingId, undefined, 'division'), { replace: true })}
      onSaved={() => void refresh()} />}
    {creating && <ChapterRawTextEditorDrawer open projectId={projectId} onClose={() => setCreating(false)} onCreate={create} />}
  </div>
}
