import { useRef, type KeyboardEvent, type PointerEvent } from 'react'

const minimum = 110
const defaultHeight = 220

export default function EditorResizer({ height, onResize }: { height: number; onResize: (height: number) => void }) {
  const drag = useRef<{ y: number; height: number } | null>(null)
  const maximum = Math.max(minimum, height, Math.round(window.innerHeight * 0.85))
  const clamp = (value: number) => Math.round(Math.max(minimum, Math.min(maximum, value)))

  function onPointerDown(event: PointerEvent<HTMLDivElement>) {
    if (event.button !== 0) return
    event.preventDefault()
    event.currentTarget.setPointerCapture(event.pointerId)
    drag.current = { y: event.clientY, height }
  }

  function onPointerMove(event: PointerEvent<HTMLDivElement>) {
    if (drag.current) onResize(clamp(drag.current.height + event.clientY - drag.current.y))
  }

  function onKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    if (event.key !== 'ArrowUp' && event.key !== 'ArrowDown') return
    event.preventDefault()
    onResize(clamp(height + (event.key === 'ArrowDown' ? 24 : -24)))
  }

  return (
    <div
      className="sqled-resizer"
      role="separator"
      aria-label="Resize the SQL editor"
      aria-orientation="horizontal"
      aria-valuemin={minimum}
      aria-valuemax={maximum}
      aria-valuenow={height}
      tabIndex={0}
      title="Drag to resize; double-click to reset"
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onLostPointerCapture={() => { drag.current = null }}
      onPointerUp={() => { drag.current = null }}
      onPointerCancel={() => { drag.current = null }}
      onDoubleClick={() => onResize(clamp(defaultHeight))}
      onKeyDown={onKeyDown}
    ><span aria-hidden="true" /></div>
  )
}
