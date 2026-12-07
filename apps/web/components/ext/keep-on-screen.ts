'use client'

import * as React from 'react'

/**
 * Garlomedia fork: keeps a floating panel inside the window, sideways.
 *
 * A submenu opens beside its parent menu, to the right or, when there is no
 * room, to the left. On a phone there is room on neither side: the parent menu
 * is most of the screen's width, so the submenu was drawn half off the left
 * edge with nothing able to scroll to it (the Download sizes of an asset's ⋯
 * menu). The positioning library slides a panel along the edge it is attached
 * to, never away from it, so it cannot fix this itself.
 *
 * The returned ref goes on the panel. Whenever the library moves the panel's
 * wrapper, the panel is measured and nudged back by the amount it overhangs,
 * with the `translate` property, which leaves the wrapper's own `transform`
 * and the panel's animation alone. A panel that already fits is not touched.
 */
export function useKeepOnScreen<T extends HTMLElement>(margin = 8): React.RefCallback<T> {
  const cleanup = React.useRef<(() => void) | null>(null)
  return React.useCallback(
    (node: T | null) => {
      cleanup.current?.()
      cleanup.current = null
      if (!node) return
      const fit = () => {
        node.style.translate = ''
        const rect = node.getBoundingClientRect()
        if (rect.width === 0) return
        const width = document.documentElement.clientWidth
        let dx = 0
        if (rect.right > width - margin) dx = width - margin - rect.right
        if (rect.left + dx < margin) dx = margin - rect.left
        if (dx !== 0) node.style.translate = `${Math.round(dx)}px 0`
      }
      fit()
      // The wrapper is placed a moment after the panel mounts, and again on
      // scroll and resize; each time its inline style changes.
      const wrapper = node.parentElement
      const observer = typeof MutationObserver === 'undefined' || !wrapper ? null : new MutationObserver(fit)
      if (observer && wrapper) observer.observe(wrapper, { attributes: true, attributeFilter: ['style'] })
      window.addEventListener('resize', fit)
      cleanup.current = () => {
        observer?.disconnect()
        window.removeEventListener('resize', fit)
      }
    },
    [margin],
  )
}

/** One ref from two: the caller's (object or callback) and ours. */
export function mergeRefs<T>(...refs: (React.Ref<T> | undefined)[]): React.RefCallback<T> {
  return (node) => {
    for (const ref of refs) {
      if (typeof ref === 'function') ref(node)
      else if (ref) (ref as React.MutableRefObject<T | null>).current = node
    }
  }
}
