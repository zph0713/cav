import { useEffect, useState, type ReactNode } from 'react'
import { Alert, Table, Tag, Typography } from 'antd'
import { useUiText } from '../../../uiText'
import { PageToolbar } from '../../../components'

/** ComfyUI 底模 / LoRA 清单：族归属、兼容底模、被哪些配方引用。 */
type BaseRow = { key: string; name: string; loader: string; family: string; used_by: string[] }
type LoraRow = { key: string; name: string; family: string; compatible_bases: string[]; used_by: string[] }
type Inventory = {
  bases: Omit<BaseRow, 'key'>[]
  loras: Omit<LoraRow, 'key'>[]
  unused_loras: string[]
  counts: { bases: number; loras: number; unused_loras: number }
}

const FAMILY_LABEL: Record<string, string> = {
  sdxl: 'SDXL 通用', sdxl_anime: 'SDXL 动漫', anima: 'anima', krea2: 'Krea2',
  qwen_image: 'Qwen-Image', qwen_image_edit: 'Qwen-Image-Edit',
  wan22: 'Wan2.2 视频', ltx2: 'LTX-2 视频', minimax_h3: 'MiniMax H3 视频',
  zimage: 'Z-Image', llm: '语言模型（非图像）', unknown: '未识别',
}

export default function ComfyInventoryTab({ header }: { header: ReactNode }) {
  const uiText = useUiText()
  const [data, setData] = useState<Inventory | null>(null)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(true)

  useEffect(() => {
    let active = true
    setLoading(true)
    setError('')
    void fetch('/api/v1/llm/comfy/inventory', { credentials: 'same-origin' })
      .then(async resp => {
        if (!resp.ok) throw new Error(`${resp.status}`)
        const body = await resp.json()
        return body.data as Inventory
      })
      .then(inv => { if (active) setData(inv) })
      .catch(err => { if (active) setError(String(err?.message || err)) })
      .finally(() => { if (active) setLoading(false) })
    return () => { active = false }
  }, [])

  const baseRows: BaseRow[] = (data?.bases || []).map((b, i) => ({ ...b, key: `b${i}` }))
  const loraRows: LoraRow[] = (data?.loras || []).map((l, i) => ({ ...l, key: `l${i}` }))

  return (
    <>
      {header}
      <PageToolbar className="management-toolbar">
        <Typography.Text type="secondary">
          {uiText("底模")} {data?.counts?.bases ?? '-'} · {uiText("LoRA")} {data?.counts?.loras ?? '-'} ·{' '}
          {uiText("未使用 LoRA")} {data?.counts?.unused_loras ?? '-'}
        </Typography.Text>
      </PageToolbar>
      {error && <Alert type="error" showIcon message={uiText("读取失败")} description={error} />}
      <Table
        size="small"
        loading={loading}
        pagination={false}
        title={() => uiText("底模 / UNET")}
        dataSource={baseRows}
        columns={[
          { title: uiText("名称"), dataIndex: 'name', ellipsis: true },
          { title: uiText("加载器"), dataIndex: 'loader', width: 190 },
          {
            title: uiText("族"), dataIndex: 'family', width: 150,
            render: (v: string) => <Tag>{FAMILY_LABEL[v] || v}</Tag>,
          },
          {
            title: uiText("被配方引用"), dataIndex: 'used_by', width: 220,
            render: (v: string[]) => (v?.length ? v.map(k => <Tag key={k} color="green">{k}</Tag>) : <Typography.Text type="secondary">—</Typography.Text>),
          },
        ]}
      />
      <Table
        size="small"
        loading={loading}
        pagination={false}
        style={{ marginTop: 16 }}
        title={() => uiText("LoRA（含可搭配底模）")}
        dataSource={loraRows}
        columns={[
          { title: uiText("名称"), dataIndex: 'name', ellipsis: true },
          {
            title: uiText("族"), dataIndex: 'family', width: 140,
            render: (v: string) => <Tag color={v === 'llm' ? 'orange' : undefined}>{FAMILY_LABEL[v] || v}</Tag>,
          },
          {
            title: uiText("可搭配底模"), dataIndex: 'compatible_bases', width: 220,
            render: (v: string[]) => (v?.length ? v.map(k => <Tag key={k}>{FAMILY_LABEL[k] || k}</Tag>) : <Typography.Text type="secondary">—</Typography.Text>),
          },
          {
            title: uiText("配方"), dataIndex: 'used_by', width: 200,
            render: (v: string[]) => (v?.length ? v.map(k => <Tag key={k} color="green">{k}</Tag>) : <Tag>{uiText("未使用")}</Tag>),
          },
        ]}
      />
    </>
  )
}
