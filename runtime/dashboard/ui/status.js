// The /api/status shape the page can render; anything else is handled like a failed refresh.
const isObject = v => typeof v === 'object' && v !== null && !Array.isArray(v);
const text = v => typeof v === 'string';

function validCard(p) {
  if (!isObject(p) || !['id','name','task','state','revision'].every(k=>text(p[k])) || !Array.isArray(p.stages)) return false;
  if ('queue' in p && !(isObject(p.queue) && Array.isArray(p.queue.items))) return false;
  if ('transition' in p && !isObject(p.transition)) return false;
  return true;
}

// Stage names on the cards. Update means a deployment for a product project; a project whose
// Update is something else (the kit's own project: a kit update) names it in its config (updateLabel).
const stageNames = {Plan:'План',Implementation:'Реалізація',Tests:'Тести',Review:'Рев’ю',Push:'Публікація',Update:'Розгортання'};
export function stageName(name, project) {
  if (name === 'Update' && project && text(project.updateLabel) && project.updateLabel.trim()) return project.updateLabel;
  return stageNames[name] ?? name;
}

export function validSnapshot(data) {
  return isObject(data) && text(data.checkedAt) && Array.isArray(data.projects) && data.projects.every(validCard);
}
