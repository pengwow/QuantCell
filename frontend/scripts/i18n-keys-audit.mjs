#!/usr/bin/env node
/**
 * i18n 词条完整性审计：防止页面把翻译键原样渲染出来。
 *
 * 三重检查：
 *   1. zh-CN / en-US 扁平化后的 key 必须一一对应，值必须是非空字符串；
 *   2. 两边 `{{placeholder}}` 集合必须一致；
 *   3. src 内 t('key') / i18n.t('key') 的静态键（含三元分支、`??`/`||` 的字面量分支）
 *      必须在中英词条里都存在；模板字面量键至少要有词条覆盖其前缀模式；
 *   4. i18n 载体（`i18nKey`/`labelKey`/`statusKey` 等字段、`*_I18N_KEYS` 映射）里的
 *      字面量 key 也必须存在。动态 key 应放进显式映射（如 MARKET_REASON_I18N_KEYS），
 *      不要用模板拼机器码——模板只要求前缀有覆盖，无法发现漏掉某个枚举值。
 *
 * 词条既有平铺带点键（indicator.foo），也有嵌套对象（share.*）；按 i18next 的路径访问
 * 统一扁平化为点路径。内置指标的动态键由 `indicator.builtin.${key}` / `.builtinDesc.*`
 * 提供，后端新增内置指标时必须同时补齐两份词条。
 *
 * 运行：cd frontend && node scripts/i18n-keys-audit.mjs
 */
import { existsSync, readdirSync, readFileSync } from 'node:fs'
import { join, relative } from 'node:path'
import { fileURLToPath } from 'node:url'
import ts from 'typescript'

const scriptDir = fileURLToPath(new URL('.', import.meta.url))
const frontendRoot = join(scriptDir, '..')
const srcDir = join(frontendRoot, 'src')
const repoRoot = join(frontendRoot, '..')
const LANGS = ['zh-CN', 'en-US']

function flatten(obj, prefix = '', out = new Map()) {
  for (const [key, value] of Object.entries(obj)) {
    const path = prefix ? `${prefix}.${key}` : key
    if (value && typeof value === 'object' && !Array.isArray(value)) flatten(value, path, out)
    else out.set(path, value)
  }
  return out
}

const messages = Object.fromEntries(
  LANGS.map((lang) => [lang, flatten(JSON.parse(readFileSync(join(repoRoot, 'i18n', `${lang}.json`), 'utf8')))]),
)

// 前端局部词条（cffexIf.ts）与根 JSON 合并后才是运行时完整资源；这里只取 key，
// 其翻译值由 src/i18n/cffexIf.test.ts 单独守护。
const errors = []
const cffexKeys = new Set()
const cffexKeysByLang = { 'zh-CN': new Set(), 'en-US': new Set() }
const cffexPath = join(srcDir, 'i18n', 'cffexIf.ts')
if (existsSync(cffexPath)) {
  const text = readFileSync(cffexPath, 'utf8')
  const sf = ts.createSourceFile(cffexPath, text, ts.ScriptTarget.Latest, true, ts.ScriptKind.TS)
  const walk = (node) => {
    let initializer = node.initializer
    if (initializer && ts.isAsExpression(initializer)) initializer = initializer.expression
    if (
      ts.isVariableDeclaration(node) &&
      ts.isIdentifier(node.name) &&
      node.name.text === 'cffexIfMessages' &&
      initializer &&
      ts.isObjectLiteralExpression(initializer)
    ) {
      for (const prop of initializer.properties) {
        if (
          ts.isPropertyAssignment(prop) &&
          ts.isObjectLiteralExpression(prop.initializer) &&
          ts.isStringLiteral(prop.name) &&
          cffexKeysByLang[prop.name.text]
        ) {
          for (const item of prop.initializer.properties) {
            if (ts.isPropertyAssignment(item) && (ts.isStringLiteral(item.name) || ts.isIdentifier(item.name))) {
              cffexKeys.add(item.name.text)
              cffexKeysByLang[prop.name.text].add(item.name.text)
            }
          }
        }
      }
    }
    ts.forEachChild(node, walk)
  }
  walk(sf)
}
for (const lang of LANGS) {
  for (const key of cffexKeys) {
    if (!cffexKeysByLang[lang].has(key)) errors.push(`[${lang}] 局部词条缺失: ${key}`)
  }
}

const allKeys = new Set([...messages['zh-CN'].keys(), ...messages['en-US'].keys()])
const allKeyList = [...allKeys]
for (const key of [...allKeys].sort()) {
  for (const lang of LANGS) {
    const value = messages[lang].get(key)
    if (value === undefined && cffexKeys.has(key)) continue
    if (typeof value !== 'string' || !value.trim()) errors.push(`[${lang}] 词条缺失或为空: ${key}`)
  }
  const zh = messages['zh-CN'].get(key)
  const en = messages['en-US'].get(key)
  if (typeof zh === 'string' && typeof en === 'string') {
    const placeholders = (text) => new Set([...text.matchAll(/\{\{\s*([\w.-]+)\s*\}\}/g)].map((m) => m[1]))
    const zhSet = placeholders(zh)
    const enSet = placeholders(en)
    const missing = [...zhSet].filter((p) => !enSet.has(p))
    const extra = [...enSet].filter((p) => !zhSet.has(p))
    if (missing.length || extra.length) {
      errors.push(`[placeholder] ${key}: zh 独有 ${JSON.stringify(missing)} / en 独有 ${JSON.stringify(extra)}`)
    }
  }
}

const files = []
function walkFiles(dir) {
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const full = join(dir, entry.name)
    if (entry.isDirectory()) walkFiles(full)
    else if (/\.tsx?$/.test(entry.name) && !entry.name.endsWith('.d.ts') && !/\.test\./.test(entry.name)) files.push(full)
  }
}
walkFiles(srcDir)

function collectStaticKeys(expr) {
  if (ts.isParenthesizedExpression(expr)) return collectStaticKeys(expr.expression)
  if (ts.isStringLiteral(expr) || ts.isNoSubstitutionTemplateLiteral(expr)) return [expr.text]
  if (ts.isConditionalExpression(expr)) {
    const left = collectStaticKeys(expr.whenTrue)
    const right = collectStaticKeys(expr.whenFalse)
    return left && right ? [...left, ...right] : null
  }
  if (
    ts.isBinaryExpression(expr) &&
    [ts.SyntaxKind.QuestionQuestionToken, ts.SyntaxKind.BarBarToken].includes(expr.operatorToken.kind)
  ) {
    const left = collectStaticKeys(expr.left)
    const right = collectStaticKeys(expr.right)
    return left && right ? [...left, ...right] : null
  }
  return null
}

function templateMatcher(node) {
  let pattern = '^'
  const escape = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
  pattern += escape(node.head.text)
  for (const span of node.templateSpans) pattern += '.*' + escape(span.literal.text)
  return new RegExp(pattern + '$')
}

let staticKeyCount = 0
let templateCount = 0
let dynamicCount = 0
let carrierKeyCount = 0
const KEY_CARRIER_PROPERTIES = new Set([
  'i18nKey',
  'labelKey',
  'statusKey',
  'subKey',
  'metaKey',
  'titleKey',
  'scopeKey',
  'valueKey',
  'sourceKey',
  'reasonKey',
])
const I18N_KEY_MAP_NAME = /(?:^|_)(?:I18N|I18N_KEYS?)$/

function literalStrings(node, out = []) {
  if (ts.isStringLiteral(node) || ts.isNoSubstitutionTemplateLiteral(node)) {
    out.push(node)
  } else if (ts.isObjectLiteralExpression(node)) {
    for (const prop of node.properties) if (ts.isPropertyAssignment(prop)) literalStrings(prop.initializer, out)
  } else if (ts.isArrayLiteralExpression(node)) {
    for (const element of node.elements) literalStrings(element, out)
  } else if (ts.isAsExpression(node) || ts.isSatisfiesExpression(node)) {
    literalStrings(node.expression, out)
  }
  return out
}
for (const file of files) {
  const source = readFileSync(file, 'utf8')
  const sf = ts.createSourceFile(file, source, ts.ScriptTarget.Latest, true, file.endsWith('x') ? ts.ScriptKind.TSX : ts.ScriptKind.TS)
  const rel = relative(frontendRoot, file)
  const visit = (node) => {
    if (ts.isPropertyAssignment(node)) {
      const name = ts.isIdentifier(node.name) || ts.isStringLiteral(node.name) ? node.name.text : ''
      if (KEY_CARRIER_PROPERTIES.has(name)) {
        for (const literal of literalStrings(node.initializer)) {
          carrierKeyCount += 1
          const pos = sf.getLineAndCharacterOfPosition(literal.getStart(sf))
          const loc = `${rel}:${pos.line + 1}`
          for (const lang of LANGS) {
            if (!messages[lang].has(literal.text) && !cffexKeys.has(literal.text)) {
              errors.push(`[${lang}] ${loc} 的 ${name} 使用了不存在的词条: ${literal.text}`)
            }
          }
        }
      }
    }
    if (
      ts.isVariableDeclaration(node) &&
      ts.isIdentifier(node.name) &&
      I18N_KEY_MAP_NAME.test(node.name.text) &&
      node.initializer
    ) {
      for (const literal of literalStrings(node.initializer)) {
        carrierKeyCount += 1
        const pos = sf.getLineAndCharacterOfPosition(literal.getStart(sf))
        const loc = `${rel}:${pos.line + 1}`
        for (const lang of LANGS) {
          if (!messages[lang].has(literal.text) && !cffexKeys.has(literal.text)) {
            errors.push(`[${lang}] ${loc} 的 ${node.name.text} 使用了不存在的词条: ${literal.text}`)
          }
        }
      }
    }
    if (ts.isCallExpression(node)) {
      const callee = ts.isIdentifier(node.expression)
        ? node.expression.text
        : ts.isPropertyAccessExpression(node.expression) ? node.expression.getText(sf) : ''
      if (callee === 't' || callee === 'i18n.t') {
        const arg = node.arguments[0]
        const pos = sf.getLineAndCharacterOfPosition(node.getStart(sf))
        const loc = `${rel}:${pos.line + 1}`
        if (!arg) {
          errors.push(`[t()] 缺少第一个参数: ${loc}`)
        } else if (ts.isTemplateExpression(arg)) {
          templateCount += 1
          const matcher = templateMatcher(arg)
          const covered = allKeyList.some((key) => matcher.test(key))
          if (!covered) errors.push(`[template] 模板键没有词条覆盖: ${loc} ${arg.getText(sf)}`)
        } else {
          const keys = collectStaticKeys(arg)
          if (keys) {
            for (const key of keys) {
              staticKeyCount += 1
              for (const lang of LANGS) {
                if (!messages[lang].has(key) && !cffexKeys.has(key)) {
                  errors.push(`[${lang}] ${loc} 使用了不存在的词条: ${key}`)
                }
              }
            }
          } else {
            dynamicCount += 1
          }
        }
      }
    }
    ts.forEachChild(node, visit)
  }
  visit(sf)
}

if (errors.length > 0) {
  console.error(`\ni18n 词条完整性审计失败：${errors.length} 项\n`)
  for (const error of errors) console.error(`  ${error}`)
  console.error('\n修复方式：把缺失的 key 同时补入 i18n/zh-CN.json 与 i18n/en-US.json；占位符、空值也必须两边一致。\n')
  process.exit(1)
}
console.log(
  `i18n 词条完整性审计通过：${files.length} 个源文件，${staticKeyCount} 个静态 t() 键引用，` +
  `${templateCount} 处模板键、${dynamicCount} 处动态键、${carrierKeyCount} 个 Key 字段/映射字面量；` +
  `中英 ${allKeys.size} 个词条（另含 ${cffexKeys.size} 个局部词条）一致。`,
)
