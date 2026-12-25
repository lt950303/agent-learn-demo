import { useEffect, useState } from 'react'
import { listProviders, type ProviderInfo } from './api'
import type { ChatModel } from './useChat'

type Props = {
  value: ChatModel | null
  onChange: (value: ChatModel) => void
  disabled: boolean
}

function defaultModel(provider: ProviderInfo): ChatModel {
  return { provider: provider.id, name: provider.name, model: provider.default_model }
}

export function ModelPicker({ value, onChange, disabled }: Props) {
  const [providers, setProviders] = useState<ProviderInfo[] | null>(null)
  const [attempt, setAttempt] = useState(0)

  useEffect(() => {
    const request = new AbortController()
    listProviders(request.signal).then(catalog => {
      if (request.signal.aborted) return
      setProviders(catalog)
      onChange(defaultModel(catalog[0]))
    }).catch(() => {
      if (!request.signal.aborted) setProviders([])
    })
    return () => request.abort()
  }, [attempt, onChange])

  if (providers?.length === 0) {
    return (
      <div className="picker-status" role="alert">
        模型加载失败
        <button type="button" onClick={() => {
          setProviders(null)
          setAttempt(n => n + 1)
        }}>重试</button>
      </div>
    )
  }
  if (!providers || !value) return <span className="picker-status" role="status">正在加载模型…</span>

  const provider = providers.find(item => item.id === value.provider)!
  return (
    <div className="model-picker">
      <svg viewBox="0 0 24 24" aria-hidden="true">
        <rect x="5" y="5" width="14" height="14" rx="3" />
        <path d="M9 2v3m6-3v3M9 19v3m6-3v3M2 9h3m-3 6h3m14-6h3m-3 6h3" />
        <rect x="9" y="9" width="6" height="6" rx="1" />
      </svg>
      <span className="picker-field">
        <select
          aria-label="模型厂商" disabled={disabled} value={provider.id}
          onChange={event => onChange(defaultModel(providers[event.target.selectedIndex]))}
        >
          {providers.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
        </select>
      </span>
      <span className="picker-separator" aria-hidden="true">/</span>
      <span className="picker-field">
        <select
          aria-label="模型" title={value.model} disabled={disabled} value={value.model}
          onChange={event => onChange({ ...value, model: event.target.value })}
        >
          {provider.models.map(id => <option key={id} value={id}>{id}</option>)}
        </select>
      </span>
    </div>
  )
}
