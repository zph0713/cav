import { useEffect, useRef, useState } from 'react'
import { Alert, Button, Empty, Image, Modal, Segmented, Spin, message } from 'antd'
import { useUiText } from '../../../../uiText'
import { StudioEntitiesApi } from '../../../../services/studioEntities'
import { assetAdapters } from '../assetAdapters'
import { buildFileDownloadUrl } from '../utils'
import type { ResourceKind } from './ResourceEditorDrawer'

const VIEWS = [
  { value: 'FRONT', label: '正面' },
  { value: 'LEFT', label: '左侧' },
  { value: 'RIGHT', label: '右侧' },
  { value: 'BACK', label: '背面' },
]

type Candidate = { task_id: string; slot_id: number; file_id: string; adopted?: boolean }

/** 抽卡：同一视角可以反复出图，直到挑中一张再采用。 */
export function AssetDrawModal({ open, kind, entityId, onClose, onChanged }: {
  open: boolean; kind: ResourceKind; entityId: string; onClose: () => void; onChanged: () => void | Promise<unknown>
}) {
  const uiText = useUiText()
  const [view, setView] = useState('FRONT')
  const [candidates, setCandidates] = useState<Candidate[]>([])
  const [loading, setLoading] = useState(false)
  const [drawing, setDrawing] = useState(false)
  const [adopting, setAdopting] = useState('')
  const [error, setError] = useState('')
  const timer = useRef<number>()

  const listUrl = (v: string) => `${import.meta.env.VITE_API_BASE ?? ''}/api/v1/studio/asset-candidates/${kind}/${entityId}/views/${v}`

  const load = async (v = view) => {
    setLoading(true)
    try {
      const response = await fetch(listUrl(v))
      const body = await response.json()
      setCandidates(body?.data?.candidates || [])
    } catch { setError(uiText("读取候选失败")) } finally { setLoading(false) }
  }

  useEffect(() => { if (open) void load(view) }, [open, view])

  useEffect(() => () => { if (timer.current) window.clearTimeout(timer.current) }, [])

  const draw = async () => {
    setDrawing(true); setError('')
    const before = candidates.length
    try {
      const slot = await StudioEntitiesApi.createImage(kind, entityId, { view_angle: view })
      const slotId = Number(slot?.data?.id)
      if (!slotId) throw new Error(uiText("图片记录创建失败"))
      const adapter = assetAdapters[kind]
      const rendered = await adapter.renderPrompt(entityId, slotId, {})
      await adapter.createGenerationTask(entityId, slotId, { ...rendered, saveAsCandidate: true })
      const deadline = Date.now() + 240_000
      const poll = async () => {
        const response = await fetch(listUrl(view))
        const body = await response.json()
        const list: Candidate[] = body?.data?.candidates || []
        setCandidates(list)
        if (list.length > before || Date.now() > deadline) { setDrawing(false); if (list.length <= before) setError(uiText("这次没出图，可以再抽一次")) }
        else timer.current = window.setTimeout(poll, 3000)
      }
      timer.current = window.setTimeout(poll, 2500)
    } catch (cause) {
      setDrawing(false)
      setError(cause instanceof Error ? cause.message : uiText("抽卡失败"))
    }
  }

  const adopt = async (fileId: string) => {
    setAdopting(fileId)
    try {
      const response = await fetch(`${listUrl(view)}/adopt`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ file_id: fileId }),
      })
      const body = await response.json()
      if (!response.ok) throw new Error(body?.message || `HTTP ${response.status}`)
      message.success(uiText("已采用这张"))
      await load(view)
      await onChanged()
    } catch (cause) { message.error(cause instanceof Error ? cause.message : uiText("采用失败")) }
    finally { setAdopting('') }
  }

  return (
    <Modal open={open} title={uiText("抽卡 · 挑一张满意的")} width={880} footer={null} onCancel={onClose}>
      <Segmented value={view} onChange={value => setView(String(value))} options={VIEWS} style={{ marginBottom: 12 }} />
      <div style={{ display: 'flex', gap: 8, marginBottom: 12 }}>
        <Button type="primary" onClick={() => void draw()} loading={drawing}>{drawing ? uiText("出图中…") : uiText("抽一张")}</Button>
        <Button onClick={() => void load(view)} loading={loading}>{uiText("刷新")}</Button>
        <span style={{ color: '#888', alignSelf: 'center' }}>{uiText("不满意就一直抽，挑中后点「采用」")}</span>
      </div>
      {error && <Alert type="error" style={{ marginBottom: 12 }} message={error} />}
      {loading && !candidates.length ? <Spin /> : !candidates.length ? <Empty description={uiText("还没有候选图")} /> : (
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(160px, 1fr))', gap: 12, maxHeight: 520, overflow: 'auto' }}>
          {candidates.map(candidate => (
            <div key={candidate.task_id} style={{ border: candidate.adopted ? '2px solid #1677ff' : '1px solid #eee', borderRadius: 8, padding: 6 }}>
              <Image src={buildFileDownloadUrl(candidate.file_id)} style={{ width: '100%', aspectRatio: '3 / 4', objectFit: 'cover', borderRadius: 6 }} />
              <Button block size="small" style={{ marginTop: 6 }} type={candidate.adopted ? 'default' : 'primary'}
                loading={adopting === candidate.file_id} onClick={() => void adopt(candidate.file_id)}>
                {candidate.adopted ? uiText("当前使用") : uiText("采用")}
              </Button>
            </div>
          ))}
        </div>
      )}
    </Modal>
  )
}
