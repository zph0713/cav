import { useEffect, useRef, useState } from 'react'
import { Alert, Button, Empty, Image, Input, Modal, Segmented, Spin, message } from 'antd'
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

type Shot = { id: number; file_id?: string | null; is_primary?: boolean; is_view_default?: boolean }

/** 抽卡：同一视角可以一次次出图，每张各占一条图片记录，挑中哪张就把哪张设为主图。 */
export function AssetDrawModal({ open, kind, entityId, onClose, onChanged }: {
  open: boolean; kind: ResourceKind; entityId: string; onClose: () => void; onChanged: () => void | Promise<unknown>
}) {
  const uiText = useUiText()
  const [view, setView] = useState('FRONT')
  const [shots, setShots] = useState<Shot[]>([])
  const [loading, setLoading] = useState(false)
  const [drawing, setDrawing] = useState(false)
  const [busyId, setBusyId] = useState<number>()
  const [extra, setExtra] = useState('')
  const [error, setError] = useState('')
  const poll = useRef<number>()

  const load = async (v = view) => {
    setLoading(true)
    try {
      const rows = await assetAdapters[kind].listImages(entityId)
      setShots(rows.filter(row => row.file_id && (row.view_angle ?? 'FRONT') === v) as Shot[])
    } catch { setError(uiText("读取图片失败")) } finally { setLoading(false) }
  }

  useEffect(() => { if (open) void load(view) }, [open, view])
  useEffect(() => () => { if (poll.current) window.clearTimeout(poll.current) }, [])

  const draw = async () => {
    setDrawing(true); setError('')
    try {
      const adapter = assetAdapters[kind]
      const slot = await StudioEntitiesApi.createImage(kind, entityId, { view_angle: view })
      const slotId = Number(slot?.data?.id)
      if (!slotId) throw new Error(uiText("图片记录创建失败"))
      const rendered = await adapter.renderPrompt(entityId, slotId, extra.trim() ? { additional_instruction: extra.trim() } : {})
      await adapter.createGenerationTask(entityId, slotId, { ...rendered, saveAsCandidate: false })
      const deadline = Date.now() + 300_000
      const wait = async () => {
        const rows = await adapter.listImages(entityId)
        const row = rows.find(item => item.id === slotId)
        if (row?.file_id) { await load(view); setDrawing(false); await onChanged(); return }
        if (Date.now() > deadline) { setDrawing(false); setError(uiText("这次没出图，可以再抽一次")); return }
        poll.current = window.setTimeout(wait, 3000)
      }
      poll.current = window.setTimeout(wait, 4000)
    } catch (cause) {
      setDrawing(false)
      setError(cause instanceof Error ? cause.message : uiText("抽卡失败"))
    }
  }

  const adopt = async (shot: Shot) => {
    setBusyId(shot.id)
    try {
      await StudioEntitiesApi.updateImage(kind, entityId, shot.id, { is_primary: true, is_view_default: true })
      message.success(uiText("已选定这张"))
      await load(view); await onChanged()
    } catch { message.error(uiText("选定失败")) } finally { setBusyId(undefined) }
  }

  return (
    <Modal open={open} title={uiText("抽卡 · 挑一张满意的")} width={900} footer={null} onCancel={onClose}>
      <Segmented value={view} onChange={value => setView(String(value))} options={VIEWS} style={{ marginBottom: 10 }} />
      <div style={{ display: 'flex', gap: 8, marginBottom: 10 }}>
        <Input value={extra} onChange={event => setExtra(event.target.value)} placeholder={uiText("本次附加要求，例如：黑色夹克、长裤、街景、全身")} />
        <Button type="primary" onClick={() => void draw()} loading={drawing}>{drawing ? uiText("出图中…") : uiText("抽一张")}</Button>
        <Button onClick={() => void load(view)} loading={loading}>{uiText("刷新")}</Button>
      </div>
      {error && <Alert type="error" style={{ marginBottom: 10 }} message={error} />}
      {loading && !shots.length ? <Spin /> : !shots.length ? <Empty description={uiText("这个视角还没有图，点「抽一张」")} /> : (
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(150px, 1fr))', gap: 10, maxHeight: 540, overflow: 'auto' }}>
          {shots.map(shot => (
            <div key={shot.id} style={{ border: shot.is_primary ? '2px solid #1677ff' : '1px solid #eee', borderRadius: 8, padding: 6 }}>
              <Image src={buildFileDownloadUrl(shot.file_id!)} style={{ width: '100%', aspectRatio: '3 / 4', objectFit: 'cover', borderRadius: 6 }} />
              <Button block size="small" style={{ marginTop: 6 }} type={shot.is_primary ? 'default' : 'primary'}
                loading={busyId === shot.id} onClick={() => void adopt(shot)}>
                {shot.is_primary ? uiText("当前使用") : uiText("用这张")}
              </Button>
            </div>
          ))}
        </div>
      )}
    </Modal>
  )
}
