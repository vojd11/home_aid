import { Component, ErrorInfo, ReactNode } from 'react'
import { Alert, AlertTitle, Box, Button } from '@mui/material'
import i18n from '../i18n'

interface ErrorBoundaryProps {
  children: ReactNode
}

interface ErrorBoundaryState {
  hasError: boolean
}

/**
 * Catches render errors anywhere below it and shows a message with a reload
 * button. Without it, one failing component leaves a blank page.
 */
export default class ErrorBoundary extends Component<ErrorBoundaryProps, ErrorBoundaryState> {
  state: ErrorBoundaryState = { hasError: false }

  // React calls this when a child throws while rendering: switch to the fallback
  static getDerivedStateFromError(): ErrorBoundaryState {
    return { hasError: true }
  }

  // Log the error and the component stack, so the cause can be found in the console
  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error('Unhandled render error:', error, info.componentStack)
  }

  // Show the children, or the error message with a reload button after a crash
  render() {
    if (!this.state.hasError) {
      return this.props.children
    }

    return (
      <Box sx={{ minHeight: '100vh', display: 'flex', alignItems: 'center', justifyContent: 'center', p: 2 }}>
        <Alert
          severity="error"
          sx={{ maxWidth: 480 }}
          action={
            <Button color="inherit" size="small" onClick={() => window.location.reload()}>
              {i18n.t('app.reload')}
            </Button>
          }
        >
          <AlertTitle>{i18n.t('app.errorTitle')}</AlertTitle>
          {i18n.t('app.errorBody')}
        </Alert>
      </Box>
    )
  }
}
