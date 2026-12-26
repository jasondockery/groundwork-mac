#!/usr/bin/env node
import fs from 'node:fs'
import path from 'node:path'
import process from 'node:process'
import { fileURLToPath } from 'node:url'

import { inspectCompassProjection } from '../.compass/check-compass.mjs'
import { generatedLocalSkillAdapters } from './generate-skill-adapters.mjs'

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')

// Materialized .agents/skills and .claude/skills content for Compass-managed
// skills is already fully validated (exact lock-bound bytes and shape) by
// inspectCompassProjection below. Groundwork-local skills get the same adapter
// treatment via generate-skill-adapters.mjs; verify those bytes here, since
// nothing else does. .codex/skills is a retired route (Compass routes Codex
// discovery through .agents/skills instead) — its absence is the expected,
// checked state.
function inspectGroundworkAdoption(sharedSkills) {
  const problems = []
  const agents = fs.readFileSync(path.join(root, 'AGENTS.md'), 'utf8')
  if (!agents.includes('.compass/COMPASS.md')) {
    problems.push('AGENTS.md does not route to .compass/COMPASS.md')
  }

  const skillNames = fs
    .readdirSync(path.join(root, 'skills'), { withFileTypes: true })
    .filter(
      (entry) => entry.isDirectory() && fs.existsSync(path.join(root, 'skills', entry.name, 'SKILL.md'))
    )
    .map((entry) => entry.name)
    .sort()
  const localSkills = skillNames.filter((name) => !sharedSkills.includes(name))
  if (localSkills.length === 0) problems.push('Groundwork-local skills are missing')

  if (fs.existsSync(path.join(root, '.codex', 'skills'))) {
    problems.push('.codex/skills is a retired discovery route and must not exist')
  }

  for (const adapter of generatedLocalSkillAdapters()) {
    const target = path.join(root, ...adapter.relativePath.split('/'))
    const current = fs.existsSync(target) ? fs.readFileSync(target, 'utf8') : undefined
    if (current !== adapter.contents) {
      problems.push(
        `${adapter.relativePath} is missing or stale; run node scripts/generate-skill-adapters.mjs`
      )
    }
  }
  return problems
}

const projection = inspectCompassProjection(root)
const sharedSkills = projection.lock?.skills ?? []
const problems = [...projection.problems, ...inspectGroundworkAdoption(sharedSkills)]

if (problems.length > 0) {
  console.error(
    `check-compass-adoption: failed (${problems.length} problem${problems.length === 1 ? '' : 's'}):`
  )
  for (const problem of problems) console.error(`- ${problem}`)
  process.exitCode = 1
} else {
  console.log(
    `check-compass-adoption: passed (${projection.lock.files.length} files, ${sharedSkills.length} shared skills, commit ${projection.lock.source.commit.slice(0, 12)})`
  )
}
