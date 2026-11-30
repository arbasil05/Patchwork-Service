function packageKey(runtime, name) {
  return runtime === 'python' ? name.toLowerCase().replace(/[-_.]+/g, '-') : name.toLowerCase();
}

export function ApplicationDependencies({ image, removingDep, onRemove }) {
  const builtins = new Set((image.testing?.dependencies || []).map((dep) => packageKey(image.runtime, dep.name)));
  const dependencies = (image.dependencies || []).filter((dep) => !builtins.has(packageKey(image.runtime, dep.name)));
  if (!dependencies.length) {
    return <p className="testing-note">No application dependencies added yet.</p>;
  }
  return (
    <ul className="dep-list">
      {dependencies.map((dep) => (
        <li key={dep.name} className="dep-item">
          <div>
            <span className="dep-name">{dep.name}</span>
            <span className="dep-version">v{dep.version}</span>
          </div>
          <button className="btn btn-danger" onClick={() => onRemove(dep.name)} disabled={removingDep === dep.name}>
            {removingDep === dep.name ? 'Removing…' : 'Remove'}
          </button>
        </li>
      ))}
    </ul>
  );
}

export default function TestingConfiguration({ image }) {
  const testing = image.testing;
  const installed = image.built_testing;
  let message = 'Included automatically when this image is built.';
  if (image.image_tag && !installed) {
    message = 'The existing image has no recorded testing support. Rebuild it to include this configuration.';
  } else if (installed) {
    message = JSON.stringify(installed) === JSON.stringify(testing)
      ? 'Included in the last successful build.'
      : 'Testing configuration has changed. Rebuild to apply it; the current image keeps its previous configuration.';
  }
  return (
    <section className="card" aria-labelledby="testing-title">
      <h2 className="card-title" id="testing-title">Testing Configuration</h2>
      {!testing ? (
        <p className="testing-note">Testing configuration is unavailable for this definition. Refresh after updating the backend.</p>
      ) : (
        <>
          <p className="testing-note">{message}</p>
          <dl className="testing-details">
            <dt>Testing Framework</dt>
            <dd>{testing.framework === 'jest' ? 'Jest' : 'pytest'}</dd>
            <dt>Built-in testing dependencies</dt>
            <dd>
              <ul className="testing-packages">
                {testing.dependencies.map((dep) => (
                  <li key={dep.name}><strong>{dep.name}</strong> {dep.version} <span className="testing-badge">Built in</span></li>
                ))}
              </ul>
            </dd>
            <dt>Default Test Command</dt>
            <dd><pre className="preview-block testing-command">{testing.default_test_command}</pre></dd>
            <dt>Report</dt>
            <dd><code>{testing.report_path}</code> ({testing.report_format})</dd>
          </dl>
          <p className="testing-note">Built-in versions are managed automatically and take precedence over older manually added copies. Django and Express integrations follow your application dependencies.</p>
        </>
      )}
    </section>
  );
}

export function BuildContextPreview({ context }) {
  const files = {
    Dockerfile: context.dockerfile,
    [context.dependency_file_name]: context.dependency_file_content,
    ...context.extra_files,
  };
  return (
    <div>
      {Object.entries(files).map(([name, content]) => (
        <div key={name}>
          <h4 className="preview-file-name">{name}</h4>
          <pre className="preview-block">{content}</pre>
        </div>
      ))}
    </div>
  );
}
