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

  static getDerivedStateFromError(): ErrorBoundaryState {
    return { hasError: true }
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error('Unhandled render error:', error, info.componentStack)
  }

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
