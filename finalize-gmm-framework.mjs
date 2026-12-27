import fs from 'node:fs/promises';
import path from 'node:path';
import { pathToFileURL } from 'node:url';

const [skill, python, destination] = process.argv.slice(2);
const workspaceDir = process.cwd();
const toolDir = path.join(skill, 'container_tools');
const { finalizePresentation } = await import(pathToFileURL(path.join(toolDir, 'artifact_tool_utils.mjs')).href);
await fs.mkdir(path.dirname(destination), { recursive: true });
await finalizePresentation({
  workspaceDir,
  candidatePath: path.join(workspaceDir, 'gmm-framework-build', 'draft.pptx'),
  finalPath: destination,
  pythonExecutable: python,
  integrityValidatorPath: path.join(toolDir, 'inspect_presentation_package_integrity.py'),
  layoutValidatorPath: path.join(toolDir, 'inspect_presentation_layout_geometry.py'),
  layoutArgs: ['--expected-slide-size-emu', '13716000,8572500', '--validate-heading-fit'],
  explicitTotalSlideCount: 1,
  fontPolicy: { basis: 'design', families: ['Microsoft YaHei'] },
  verifyArtifactToolImport: true,
  receiptPath: path.join(workspaceDir, 'gmm-framework-build', 'validation.json'),
});
