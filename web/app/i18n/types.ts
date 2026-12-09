import { LanguagesArr } from './language'

// Define types for all translation files
type TranslationKeys = {
  auth: typeof import('./en-US/auth').default
  common: typeof import('./en-US/common').default
  model: typeof import('./en-US/model').default
  chat: typeof import('./en-US/chat').default
  console: typeof import('./en-US/console').default
  workflow: typeof import('./en-US/workflow').default
  system: typeof import('./en-US/system').default
  notification: typeof import('./en-US/notification').default
}

// Convert nested objects to dot-separated string paths
type DotPrefix<T extends string> = T extends '' ? '' : `.${T}`

type DotNotation<T> = (
  T extends object ?
    {
      [K in Exclude<keyof T, symbol>]: `${K}${DotPrefix<DotNotation<T[K]>>}`
    }[Exclude<keyof T, symbol>]
    : ''
) extends infer D ? Extract<D, string> : never

// Generate all possible translation keys, all keys need namespace
export type TranslationKey = {
  [K in keyof TranslationKeys]: `${K}.${DotNotation<TranslationKeys[K]>}`
}[keyof TranslationKeys]

// Define language type
export type Locale = (typeof LanguagesArr)[number]

// Define translation function type
export type TFunction = (key: TranslationKey, options?: any) => string

// Define return type for useTranslation hook
export interface UseTranslationResponse {
  t: TFunction
  i18n: {
    language: Locale
    changeLanguage: (lng: Locale) => Promise<void>
  }
} 
