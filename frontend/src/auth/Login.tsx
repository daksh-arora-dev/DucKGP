import { useEffect, useState, type FormEvent } from 'react';
import { Check, Circle, Eye, EyeOff } from 'lucide-react';
import { supabase } from '../lib/supabase';
import Duck from '../components/Duck';

type Mode = 'login' | 'signup' | 'forgot' | 'recovery';

const PASSWORD_RULES = [
  { label: 'At least 12 characters', test: (value: string) => value.length >= 12 },
  { label: 'One uppercase letter', test: (value: string) => /[A-Z]/.test(value) },
  { label: 'One lowercase letter', test: (value: string) => /[a-z]/.test(value) },
  { label: 'One number', test: (value: string) => /[0-9]/.test(value) },
  { label: 'One special character', test: (value: string) => /[^A-Za-z0-9\s]/.test(value) },
  { label: 'No spaces', test: (value: string) => !/\s/.test(value) },
];

function PasswordChecklist({ value }: { value: string }) {
  return (
    <ul className="password-rules" aria-label="Password requirements" aria-live="polite">
      {PASSWORD_RULES.map((rule) => {
        const valid = rule.test(value);
        const Icon = valid ? Check : Circle;
        return (
          <li key={rule.label} className={valid ? 'valid' : ''}>
            <Icon size={14} aria-hidden="true" />
            <span>{rule.label}</span>
          </li>
        );
      })}
    </ul>
  );
}

function PasswordInput({
  id,
  label,
  value,
  onChange,
  visible,
  onToggle,
  autoComplete,
}: {
  id: string;
  label: string;
  value: string;
  onChange: (value: string) => void;
  visible: boolean;
  onToggle: () => void;
  autoComplete: string;
}) {
  const ToggleIcon = visible ? EyeOff : Eye;
  return (
    <>
      <label htmlFor={id}>{label}</label>
      <div className="password-field">
        <input
          id={id}
          type={visible ? 'text' : 'password'}
          placeholder={label}
          value={value}
          onChange={(event) => onChange(event.target.value)}
          autoComplete={autoComplete}
          required
        />
        <button
          type="button"
          className="password-toggle"
          aria-label={visible ? 'Hide password' : 'Show password'}
          aria-pressed={visible}
          onClick={onToggle}
        >
          <ToggleIcon size={17} aria-hidden="true" />
        </button>
      </div>
    </>
  );
}

export default function Login({
  recoveryMode = false,
  onRecoveryComplete,
}: {
  recoveryMode?: boolean;
  onRecoveryComplete?: () => void;
}) {
  const [mode, setMode] = useState<Mode>(recoveryMode ? 'recovery' : 'login');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');
  const [showPassword, setShowPassword] = useState(false);
  const [showConfirmation, setShowConfirmation] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [recoveryComplete, setRecoveryComplete] = useState(false);

  useEffect(() => {
    if (recoveryMode) setMode('recovery');
  }, [recoveryMode]);

  const passwordValid = PASSWORD_RULES.every((rule) => rule.test(password));
  const isPasswordForm = mode === 'signup' || mode === 'recovery';

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setLoading(true);
    setError('');
    setMessage('');

    try {
      if (mode === 'forgot') {
        const { error } = await supabase.auth.resetPasswordForEmail(email.trim(), {
          redirectTo: window.location.origin,
        });
        if (error) throw error;
        setMessage('If an account uses that email, a reset link is on its way.');
      } else if (mode === 'signup' || mode === 'recovery') {
        if (!passwordValid) throw new Error('Meet every password requirement before continuing.');
        if (mode === 'recovery' && password !== confirmPassword) {
          throw new Error('The passwords do not match.');
        }

        if (mode === 'signup') {
          const { data, error } = await supabase.auth.signUp({
            email: email.trim(),
            password,
            options: { emailRedirectTo: window.location.origin },
          });
          if (error) throw error;
          if (!data.session) setMessage('Check your email for a confirmation link, then sign in.');
        } else {
          const { error } = await supabase.auth.updateUser({ password });
          if (error) throw error;
          setRecoveryComplete(true);
        }
      } else {
        const { error } = await supabase.auth.signInWithPassword({
          email: email.trim(),
          password,
        });
        if (error) throw error;
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Authentication failed');
    } finally {
      setLoading(false);
    }
  }

  const title = mode === 'login' ? 'Welcome back'
    : mode === 'signup' ? 'Create your account'
      : mode === 'forgot' ? 'Reset your password'
        : recoveryComplete ? 'Password updated' : 'Choose a new password';

  return (
    <div className="auth-page">
      <div className="auth-card auth-login-card">
        <div className="auth-brand"><Duck size={72} /><h1>DucKGP</h1></div>
        <p className="auth-tagline">Your IIT Kharagpur AI Assistant</p>
        <h2>{title}</h2>

        {recoveryComplete ? (
          <div className="auth-complete">
            <p className="auth-message">Your password has been changed.</p>
            <button type="button" onClick={onRecoveryComplete}>Continue</button>
          </div>
        ) : (
          <form onSubmit={handleSubmit}>
            {(mode === 'login' || mode === 'signup' || mode === 'forgot') && <>
              <label htmlFor="auth-email">Email</label>
              <input
                id="auth-email"
                type="email"
                placeholder="you@example.com"
                value={email}
                onChange={(event) => setEmail(event.target.value)}
                autoComplete="email"
                required
              />
            </>}

            {(mode === 'login' || mode === 'signup' || mode === 'recovery') && <>
              <PasswordInput
                id="auth-password"
                label={mode === 'recovery' ? 'New password' : 'Password'}
                value={password}
                onChange={setPassword}
                visible={showPassword}
                onToggle={() => setShowPassword((value) => !value)}
                autoComplete={mode === 'login' ? 'current-password' : 'new-password'}
              />
              {isPasswordForm && <PasswordChecklist value={password} />}
            </>}

            {mode === 'recovery' && <>
              <PasswordInput
                id="auth-confirm-password"
                label="Confirm new password"
                value={confirmPassword}
                onChange={setConfirmPassword}
                visible={showConfirmation}
                onToggle={() => setShowConfirmation((value) => !value)}
                autoComplete="new-password"
              />
            </>}

            {mode === 'login' && (
              <button type="button" className="auth-link forgot-link" onClick={() => {
                setMode('forgot'); setError(''); setMessage('');
              }}>
                Forgot password?
              </button>
            )}

            {error && <p className="auth-error" role="alert">{error}</p>}
            {message && <p className="auth-message" role="status">{message}</p>}

            <button
              type="submit"
              disabled={loading || (isPasswordForm && !passwordValid) || (mode === 'recovery' && password !== confirmPassword)}
            >
              {loading ? 'Please wait…'
                : mode === 'login' ? 'Sign in'
                  : mode === 'signup' ? 'Create account'
                    : mode === 'forgot' ? 'Send reset link' : 'Update password'}
            </button>
          </form>
        )}

        {!recoveryMode && !recoveryComplete && (
          <button
            type="button"
            className="auth-switch"
            onClick={() => {
              setMode(mode === 'login' ? 'signup' : 'login');
              setError('');
              setMessage('');
              setPassword('');
              setConfirmPassword('');
            }}
          >
            {mode === 'signup' ? 'Already have an account? Sign in'
              : mode === 'forgot' ? 'Back to sign in'
                : "New to DucKGP? Create an account"}
          </button>
        )}
      </div>
    </div>
  );
}
