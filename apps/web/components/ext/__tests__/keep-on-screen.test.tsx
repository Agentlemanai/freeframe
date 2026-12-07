import { describe, it, expect, afterEach } from 'vitest'
import * as React from 'react'
import { render, cleanup } from '@testing-library/react'
import { mergeRefs, useKeepOnScreen } from '../keep-on-screen'

// A submenu opens beside its parent menu. On a phone there is room on neither
// side, and the Download sizes of an asset's ⋯ menu were drawn half off the left
// edge. The hook nudges a panel back by the amount it overhangs.
//
// jsdom lays nothing out, so the panel's box and the window's width are given.

function Panel({ box, outer }: { box: { left: number; right: number }; outer?: React.Ref<HTMLDivElement> }) {
  const keep = useKeepOnScreen<HTMLDivElement>()
  const ref = React.useMemo(() => mergeRefs<HTMLDivElement>(outer, keep), [outer, keep])
  return (
    <div data-testid="wrapper">
      <div
        data-testid="panel"
        ref={(node) => {
          // the box as the positioning library placed it, before any nudge
          if (node) node.getBoundingClientRect = () => ({ ...box, width: box.right - box.left, top: 0, bottom: 40, height: 40, x: box.left, y: 0, toJSON: () => ({}) }) as DOMRect
          ref(node)
        }}
      />
    </div>
  )
}

function windowWidth(px: number) {
  Object.defineProperty(document.documentElement, 'clientWidth', { configurable: true, value: px })
}

afterEach(cleanup)

describe('useKeepOnScreen', () => {
  it('moves a panel that hangs off the left edge back inside, with a margin', () => {
    windowWidth(393)
    const { getByTestId } = render(<Panel box={{ left: -45, right: 165 }} />)
    expect(getByTestId('panel').style.translate).toBe('53px 0')
  })

  it('moves a panel that hangs off the right edge back inside', () => {
    windowWidth(393)
    const { getByTestId } = render(<Panel box={{ left: 250, right: 460 }} />)
    expect(getByTestId('panel').style.translate).toBe('-75px 0')
  })

  it('leaves a panel that fits where it is', () => {
    windowWidth(1360)
    const { getByTestId } = render(<Panel box={{ left: 600, right: 810 }} />)
    expect(getByTestId('panel').style.translate).toBe('')
  })

  it('keeps the left edge when a panel is wider than the window', () => {
    windowWidth(320)
    const { getByTestId } = render(<Panel box={{ left: 20, right: 380 }} />)
    // moved left to clear the right edge would put its start off-screen: the start wins
    expect(getByTestId('panel').style.translate).toBe('-12px 0')
  })

  it('measures again when the wrapper is moved', async () => {
    windowWidth(393)
    const box = { left: 100, right: 310 }
    const { getByTestId } = render(<Panel box={box} />)
    expect(getByTestId('panel').style.translate).toBe('')
    box.left = -45
    box.right = 165
    getByTestId('wrapper').style.transform = 'translate(-45px, 300px)'
    await new Promise((r) => setTimeout(r, 0))
    expect(getByTestId('panel').style.translate).toBe('53px 0')
  })

  it("passes the node on to the caller's ref as well", () => {
    windowWidth(393)
    const outer = React.createRef<HTMLDivElement>()
    const { getByTestId } = render(<Panel box={{ left: 10, right: 100 }} outer={outer} />)
    expect(outer.current).toBe(getByTestId('panel'))
  })
})
