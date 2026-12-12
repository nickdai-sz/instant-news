import { type ComponentType, useMemo } from "react"
import { createRoot } from "react-dom/client"
import { setNonce } from "get-nonce"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "./ui/select"
import {
  Combobox,
  ComboboxCollection,
  ComboboxContent,
  ComboboxEmpty,
  ComboboxGroup,
  ComboboxInput,
  ComboboxItem,
  ComboboxLabel,
  ComboboxList,
} from "./ui/combobox"

const styleNonce = document.querySelector<HTMLMetaElement>('meta[name="channel-style-nonce"]')?.content
if (styleNonce) setNonce(styleNonce)

type Option = {
  value: string
  label: string
  group?: string
  keywords?: string
}

type ControlProps = {
  id: string
  options: Option[]
  value: string
  disabled?: boolean
  label?: string
  placeholder?: string
  descriptionId?: string
  freeText?: boolean
  emptyMessage?: string
  onValueChange?: (value: string) => void
  container?: HTMLElement
}

function ChannelSelect({ id, options, value, disabled, label, placeholder, descriptionId, onValueChange, container }: ControlProps) {
  return (
    <Select value={value} disabled={disabled} onValueChange={onValueChange}>
      <SelectTrigger id={id} aria-label={label} aria-describedby={descriptionId} className="w-full bg-background">
        <SelectValue placeholder={placeholder} />
      </SelectTrigger>
      <SelectContent position="popper" align="start" container={container} nonce={styleNonce} className="w-max">
        {options.map(option => (
          <SelectItem key={option.value} value={option.value} data-value={option.value}>{option.label}</SelectItem>
        ))}
      </SelectContent>
    </Select>
  )
}

function matchesOption(item: Option, query: string) {
  const haystack = [item.label, item.value, item.group, item.keywords].filter(Boolean)
    .join(" ").normalize("NFKC").toLowerCase()
  return query.normalize("NFKC").trim().toLowerCase().split(/\s+/u).every(term => haystack.includes(term))
}

function ChannelCombobox({
  id, options, value, disabled, label, placeholder, descriptionId, freeText, emptyMessage, onValueChange, container,
}: ControlProps) {
  const groups = useMemo(() => {
    const grouped = new Map<string, Option[]>()
    for (const item of options) {
      const name = item.group ?? ""
      if (!grouped.has(name)) grouped.set(name, [])
      grouped.get(name)!.push(item)
    }
    return Array.from(grouped, ([label, items]) => ({ label, items }))
  }, [options])

  return (
    <Combobox
      items={groups}
      disabled={disabled}
      autoHighlight
      openOnInputClick
      value={options.find(option => option.value === value) ?? null}
      inputValue={freeText ? value : undefined}
      isItemEqualToValue={(item, selected) => item.value === selected.value}
      itemToStringLabel={item => freeText ? item.value : item.label}
      itemToStringValue={item => item.value}
      filter={matchesOption}
      onValueChange={item => { if (item) onValueChange?.(item.value) }}
      onInputValueChange={(text, details) => {
        if (freeText && (details.reason === "input-change" || details.reason === "clear-press")) {
          onValueChange?.(text)
        }
      }}
    >
      <ComboboxInput
        id={id}
        aria-label={label}
        aria-describedby={descriptionId}
        placeholder={placeholder}
        disabled={disabled}
        autoComplete="off"
        spellCheck={false}
        onFocus={freeText ? undefined : event => event.currentTarget.select()}
        className="w-full bg-background"
      />
      <ComboboxContent container={container} className="min-w-0">
        <ComboboxEmpty>{emptyMessage}</ComboboxEmpty>
        <ComboboxList>
          {group => (
            <ComboboxGroup key={group.label} items={group.items}>
              {group.label && <ComboboxLabel>{group.label}</ComboboxLabel>}
              <ComboboxCollection>
                {(item: Option) => <ComboboxItem key={item.value} value={item}>{item.label}</ComboboxItem>}
              </ComboboxCollection>
            </ComboboxGroup>
          )}
        </ComboboxList>
      </ComboboxContent>
    </Combobox>
  )
}

function mountControl(host: HTMLElement, Component: ComponentType<ControlProps>, props: ControlProps) {
  const root = createRoot(host)
  // The browser makes content outside an open modal dialog inert.
  let config = { ...props, container: host.closest("dialog") ?? undefined }
  const onValueChange = (value: string) => {
    update({ value })
    props.onValueChange?.(value)
  }
  function update(changes: Partial<ControlProps>) {
    config = { ...config, ...changes }
    root.render(<Component {...config} onValueChange={onValueChange} />)
  }
  update({})

  return {
    update,
    get value() { return config.value },
    set value(value: string) { if (config.value !== value) update({ value }) },
    set disabled(disabled: boolean) { update({ disabled }) },
    focus() { requestAnimationFrame(() => document.getElementById(config.id)?.focus()) },
  }
}

export function mountSelect(host: HTMLElement, props: ControlProps) {
  return mountControl(host, ChannelSelect, props)
}

export function mountCombobox(host: HTMLElement, props: ControlProps) {
  return mountControl(host, ChannelCombobox, props)
}
