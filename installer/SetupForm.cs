using System;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Net;
using System.Reflection;
using System.Text.RegularExpressions;
using System.Threading;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Markup;
using System.Windows.Media;
using System.Windows.Media.Animation;
using System.Windows.Media.Imaging;
using Microsoft.Win32;

namespace ThunderClipsInstaller {
    public class InstallerApp {
        private const string AppName = "ThunderClips";
        private const string AppDisplayName = "ThunderClips · AI Clip Studio";
        private const string AppVersion = "0.4.6";
        private const string AppPublisher = "ThunderClips Studio";
        private const string UninstallRegKey = @"Software\Microsoft\Windows\CurrentVersion\Uninstall\ThunderClips";
        private const string WebView2ClientGuid = "{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}";

        private readonly string targetDir;
        private readonly string exePath;

        private Window win;
        private TextBlock txtHeading;
        private TextBlock txtSubBadge;
        private TextBlock txtDesc;
        private TextBlock txtPath;
        private TextBlock txtDiskInfo;
        private TextBlock txtStatus;
        private long requiredInstallBytes = 0;
        private TextBlock txtPercent;
        private Border progressFill;
        private Border progressTrack;

        private StackPanel panelInstallOptions;
        private StackPanel panelUninstallOptions;
        private CheckBox chkDesktop;
        private CheckBox chkLaunchAfter;
        private CheckBox chkDeleteUserData;

        private Button btnPrimary;
        private Button btnSecondary;
        private Button btnCancel;
        private Button btnWinClose;
        private Image imgLogo;

        private bool isBusy = false;
        private bool isCompleted = false;
        private bool isAutoUpdate = false;
        private string currentAction = "install";

        private const string MainXaml = @"
<Window xmlns='http://schemas.microsoft.com/winfx/2006/xaml/presentation'
        xmlns:x='http://schemas.microsoft.com/winfx/2006/xaml'
        Title='ThunderClips · Instalador'
        Width='620' Height='480'
        WindowStartupLocation='CenterScreen'
        WindowStyle='None'
        AllowsTransparency='True'
        Background='Transparent'
        ResizeMode='NoResize'>
    <Window.Resources>
        <!-- Pill Toggle Switch estilo moderno -->
        <Style x:Key='ModernToggle' TargetType='CheckBox'>
            <Setter Property='Foreground' Value='#E2E8F0'/>
            <Setter Property='FontSize' Value='13'/>
            <Setter Property='Cursor' Value='Hand'/>
            <Setter Property='Template'>
                <Setter.Value>
                    <ControlTemplate TargetType='CheckBox'>
                        <Grid Background='Transparent' Margin='0,4'>
                            <Grid.ColumnDefinitions>
                                <ColumnDefinition Width='44'/>
                                <ColumnDefinition Width='*'/>
                            </Grid.ColumnDefinitions>
                            <Border x:Name='Track' Width='36' Height='20' CornerRadius='10' Background='#232D45' BorderBrush='#334155' BorderThickness='1' HorizontalAlignment='Left' VerticalAlignment='Center'>
                                <Ellipse x:Name='Thumb' Width='14' Height='14' Fill='#94A3B8' HorizontalAlignment='Left' Margin='2,0,0,0'/>
                            </Border>
                            <ContentPresenter Grid.Column='1' VerticalAlignment='Center' Margin='4,0,0,0'/>
                        </Grid>
                        <ControlTemplate.Triggers>
                            <Trigger Property='IsChecked' Value='True'>
                                <Setter TargetName='Track' Property='Background' Value='#6D28D9'/>
                                <Setter TargetName='Track' Property='BorderBrush' Value='#8B5CF6'/>
                                <Setter TargetName='Thumb' Property='Fill' Value='#FFFFFF'/>
                                <Setter TargetName='Thumb' Property='HorizontalAlignment' Value='Right'/>
                                <Setter TargetName='Thumb' Property='Margin' Value='0,0,2,0'/>
                            </Trigger>
                            <Trigger Property='IsEnabled' Value='False'>
                                <Setter Property='Opacity' Value='0.5'/>
                            </Trigger>
                        </ControlTemplate.Triggers>
                    </ControlTemplate>
                </Setter.Value>
            </Setter>
        </Style>

        <!-- Botón Principal Gradiente -->
        <Style x:Key='PrimaryBtn' TargetType='Button'>
            <Setter Property='Foreground' Value='#FFFFFF'/>
            <Setter Property='FontSize' Value='13.5'/>
            <Setter Property='FontWeight' Value='SemiBold'/>
            <Setter Property='Height' Value='42'/>
            <Setter Property='Cursor' Value='Hand'/>
            <Setter Property='Template'>
                <Setter.Value>
                    <ControlTemplate TargetType='Button'>
                        <Border x:Name='Bg' CornerRadius='11' Padding='20,0'>
                            <Border.Background>
                                <LinearGradientBrush StartPoint='0,0' EndPoint='1,0'>
                                    <GradientStop Color='#8B5CF6' Offset='0'/>
                                    <GradientStop Color='#6366F1' Offset='1'/>
                                </LinearGradientBrush>
                            </Border.Background>
                            <ContentPresenter HorizontalAlignment='Center' VerticalAlignment='Center'/>
                        </Border>
                        <ControlTemplate.Triggers>
                            <Trigger Property='IsMouseOver' Value='True'>
                                <Setter TargetName='Bg' Property='Opacity' Value='0.9'/>
                            </Trigger>
                            <Trigger Property='IsPressed' Value='True'>
                                <Setter TargetName='Bg' Property='Opacity' Value='0.78'/>
                            </Trigger>
                            <Trigger Property='IsEnabled' Value='False'>
                                <Setter TargetName='Bg' Property='Opacity' Value='0.45'/>
                            </Trigger>
                        </ControlTemplate.Triggers>
                    </ControlTemplate>
                </Setter.Value>
            </Setter>
        </Style>

        <!-- Botón Secundario -->
        <Style x:Key='GhostBtn' TargetType='Button'>
            <Setter Property='Foreground' Value='#CBD5E1'/>
            <Setter Property='FontSize' Value='13'/>
            <Setter Property='FontWeight' Value='Medium'/>
            <Setter Property='Height' Value='42'/>
            <Setter Property='Cursor' Value='Hand'/>
            <Setter Property='Template'>
                <Setter.Value>
                    <ControlTemplate TargetType='Button'>
                        <Border x:Name='Bg' CornerRadius='11' Background='#182136' BorderBrush='#2D3B5B' BorderThickness='1' Padding='16,0'>
                            <ContentPresenter HorizontalAlignment='Center' VerticalAlignment='Center'/>
                        </Border>
                        <ControlTemplate.Triggers>
                            <Trigger Property='IsMouseOver' Value='True'>
                                <Setter TargetName='Bg' Property='Background' Value='#222D48'/>
                            </Trigger>
                            <Trigger Property='IsEnabled' Value='False'>
                                <Setter TargetName='Bg' Property='Opacity' Value='0.45'/>
                            </Trigger>
                        </ControlTemplate.Triggers>
                    </ControlTemplate>
                </Setter.Value>
            </Setter>
        </Style>

        <!-- Botón Peligro / Desinstalar -->
        <Style x:Key='DangerBtn' TargetType='Button'>
            <Setter Property='Foreground' Value='#FCA5A5'/>
            <Setter Property='FontSize' Value='13'/>
            <Setter Property='FontWeight' Value='SemiBold'/>
            <Setter Property='Height' Value='42'/>
            <Setter Property='Cursor' Value='Hand'/>
            <Setter Property='Template'>
                <Setter.Value>
                    <ControlTemplate TargetType='Button'>
                        <Border x:Name='Bg' CornerRadius='11' Background='#3B1520' BorderBrush='#7F1D1D' BorderThickness='1' Padding='16,0'>
                            <ContentPresenter HorizontalAlignment='Center' VerticalAlignment='Center'/>
                        </Border>
                        <ControlTemplate.Triggers>
                            <Trigger Property='IsMouseOver' Value='True'>
                                <Setter TargetName='Bg' Property='Background' Value='#521C2B'/>
                            </Trigger>
                            <Trigger Property='IsEnabled' Value='False'>
                                <Setter TargetName='Bg' Property='Opacity' Value='0.45'/>
                            </Trigger>
                        </ControlTemplate.Triggers>
                    </ControlTemplate>
                </Setter.Value>
            </Setter>
        </Style>
    </Window.Resources>

    <Grid Margin='16'>
        <Border x:Name='MainCard' CornerRadius='20' Background='#0B0F1A' BorderBrush='#25304B' BorderThickness='1.2'>
            <Border.Effect>
                <DropShadowEffect Color='#000000' BlurRadius='26' ShadowDepth='4' Opacity='0.72'/>
            </Border.Effect>
            <Grid>
                <Grid.RowDefinitions>
                    <RowDefinition Height='96'/>
                    <RowDefinition Height='*'/>
                    <RowDefinition Height='72'/>
                </Grid.RowDefinitions>

                <!-- Hero Header -->
                <Border x:Name='DragHeader' Grid.Row='0' CornerRadius='20,20,0,0' BorderBrush='#1D2740' BorderThickness='0,0,0,1'>
                    <Border.Background>
                        <LinearGradientBrush StartPoint='0,0' EndPoint='1,1'>
                            <GradientStop Color='#1B1535' Offset='0'/>
                            <GradientStop Color='#0F1526' Offset='0.6'/>
                            <GradientStop Color='#0C111E' Offset='1'/>
                        </LinearGradientBrush>
                    </Border.Background>
                    <Grid Margin='24,0,18,0'>
                        <Grid.ColumnDefinitions>
                            <ColumnDefinition Width='56'/>
                            <ColumnDefinition Width='*'/>
                            <ColumnDefinition Width='Auto'/>
                        </Grid.ColumnDefinitions>

                        <Border Width='48' Height='48' CornerRadius='14' Background='#1D253E' BorderBrush='#4C3A8A' BorderThickness='1' HorizontalAlignment='Left'>
                            <Image x:Name='ImgLogo' Width='34' Height='34' RenderOptions.BitmapScalingMode='HighQuality'/>
                        </Border>

                        <StackPanel Grid.Column='1' VerticalAlignment='Center' Margin='8,0,0,0'>
                            <StackPanel Orientation='Horizontal' VerticalAlignment='Center'>
                                <TextBlock Text='ThunderClips' FontSize='20' FontWeight='Bold' Foreground='#FFFFFF'/>
                                <Border CornerRadius='7' Background='#2E1F5E' BorderBrush='#6D28D9' BorderThickness='1' Padding='8,2' Margin='10,2,0,0' VerticalAlignment='Center'>
                                    <TextBlock Text='v0.4.6' FontSize='11' FontWeight='Bold' Foreground='#C4B5FD'/>
                                </Border>
                            </StackPanel>
                            <TextBlock Text='AI Clip Studio · Asistente de Instalación Oficial' FontSize='12.5' Foreground='#94A3B8' Margin='0,3,0,0'/>
                        </StackPanel>

                        <StackPanel Grid.Column='2' Orientation='Horizontal' VerticalAlignment='Top' Margin='0,14,0,0'>
                            <Button x:Name='BtnMin' Content='—' Width='30' Height='30' Foreground='#94A3B8' Background='Transparent' BorderThickness='0' FontSize='13' Cursor='Hand'/>
                            <Button x:Name='BtnWinClose' Content='✕' Width='30' Height='30' Foreground='#94A3B8' Background='Transparent' BorderThickness='0' FontSize='13' Cursor='Hand' Margin='4,0,0,0'/>
                        </StackPanel>
                    </Grid>
                </Border>

                <!-- Cuerpo central -->
                <Grid Grid.Row='1' Margin='24,18,24,10'>
                    <Border CornerRadius='14' Background='#111829' BorderBrush='#222E4A' BorderThickness='1' Padding='20,16'>
                        <Grid>
                            <Grid.RowDefinitions>
                                <RowDefinition Height='Auto'/>
                                <RowDefinition Height='Auto'/>
                                <RowDefinition Height='Auto'/>
                                <RowDefinition Height='*'/>
                                <RowDefinition Height='Auto'/>
                            </Grid.RowDefinitions>

                            <TextBlock x:Name='TxtHeading' Grid.Row='0' Text='Instalar ThunderClips' FontSize='16' FontWeight='Bold' Foreground='#F8FAFC'/>
                            <TextBlock x:Name='TxtSubBadge' Grid.Row='1' Text='' FontSize='11.5' FontWeight='SemiBold' Foreground='#38BDF8' Margin='0,4,0,0' Visibility='Collapsed'/>
                            <TextBlock x:Name='TxtDesc' Grid.Row='2' Text='' FontSize='12.5' Foreground='#94A3B8' TextWrapping='Wrap' Margin='0,6,0,10'/>

                            <StackPanel Grid.Row='3' VerticalAlignment='Top'>
                                <Border CornerRadius='8' Background='#0A0E18' BorderBrush='#1E2840' BorderThickness='1' Padding='10,7' Margin='0,0,0,10'>
                                    <StackPanel>
                                        <TextBlock x:Name='TxtPath' Text='' FontFamily='Consolas' FontSize='11.5' Foreground='#A78BFA' TextTrimming='CharacterEllipsis'/>
                                        <TextBlock x:Name='TxtDiskInfo' Text='Calculando tamaño de instalación...' FontSize='11' Foreground='#94A3B8' Margin='0,3,0,0'/>
                                    </StackPanel>
                                </Border>

                                <StackPanel x:Name='PanelInstallOptions'>
                                    <CheckBox x:Name='ChkDesktop' Style='{StaticResource ModernToggle}' Content='Crear acceso directo en el Escritorio' IsChecked='True'/>
                                    <CheckBox x:Name='ChkLaunchAfter' Style='{StaticResource ModernToggle}' Content='Abrir ThunderClips automáticamente al finalizar' IsChecked='True'/>
                                </StackPanel>

                                <StackPanel x:Name='PanelUninstallOptions' Visibility='Collapsed'>
                                    <CheckBox x:Name='ChkDeleteUserData' Style='{StaticResource ModernToggle}' Content='Eliminar también mis clips, proyectos y configuración' IsChecked='False'/>
                                </StackPanel>
                            </StackPanel>

                            <StackPanel Grid.Row='4' VerticalAlignment='Bottom' Margin='0,8,0,0'>
                                <Grid Margin='0,0,0,6'>
                                    <TextBlock x:Name='TxtStatus' Text='Listo para comenzar.' FontSize='12' Foreground='#CBD5E1' HorizontalAlignment='Left' TextTrimming='CharacterEllipsis' MaxWidth='440'/>
                                    <TextBlock x:Name='TxtPercent' Text='0%' FontSize='12' FontWeight='Bold' Foreground='#C4B5FD' HorizontalAlignment='Right'/>
                                </Grid>
                                <Border x:Name='ProgressTrack' Height='10' CornerRadius='5' Background='#1B243B' ClipToBounds='True'>
                                    <Border x:Name='ProgressFill' HorizontalAlignment='Left' Width='0' Height='10' CornerRadius='5'>
                                        <Border.Background>
                                            <LinearGradientBrush StartPoint='0,0' EndPoint='1,0'>
                                                <GradientStop Color='#8B5CF6' Offset='0'/>
                                                <GradientStop Color='#38BDF8' Offset='1'/>
                                            </LinearGradientBrush>
                                        </Border.Background>
                                    </Border>
                                </Border>
                            </StackPanel>
                        </Grid>
                    </Border>
                </Grid>

                <!-- Barra inferior -->
                <Grid Grid.Row='2' Margin='24,0,24,18'>
                    <Grid.ColumnDefinitions>
                        <ColumnDefinition Width='Auto'/>
                        <ColumnDefinition Width='*'/>
                        <ColumnDefinition Width='Auto'/>
                        <ColumnDefinition Width='Auto'/>
                    </Grid.ColumnDefinitions>

                    <Button x:Name='BtnCancel' Grid.Column='0' Style='{StaticResource GhostBtn}' Content='Cancelar' MinWidth='105'/>
                    <Button x:Name='BtnSecondary' Grid.Column='2' Style='{StaticResource DangerBtn}' Content='Desinstalar' MinWidth='135' Margin='0,0,10,0' Visibility='Collapsed'/>
                    <Button x:Name='BtnPrimary' Grid.Column='3' Style='{StaticResource PrimaryBtn}' Content='Instalar v0.4.6' MinWidth='185'/>
                </Grid>
            </Grid>
        </Border>
    </Grid>
</Window>";

        public InstallerApp(bool uninstallMode, bool autoUpdateMode = false) {
            this.isAutoUpdate = autoUpdateMode && !uninstallMode;
            string localApp = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            this.targetDir = Path.Combine(localApp, "Programs", AppName);
            this.exePath = Path.Combine(this.targetDir, "ThunderClips.exe");

            this.win = (Window)XamlReader.Parse(MainXaml);
            this.txtHeading = (TextBlock)win.FindName("TxtHeading");
            this.txtSubBadge = (TextBlock)win.FindName("TxtSubBadge");
            this.txtDesc = (TextBlock)win.FindName("TxtDesc");
            this.txtPath = (TextBlock)win.FindName("TxtPath");
            this.txtDiskInfo = (TextBlock)win.FindName("TxtDiskInfo");
            this.txtStatus = (TextBlock)win.FindName("TxtStatus");
            this.txtPercent = (TextBlock)win.FindName("TxtPercent");
            this.progressFill = (Border)win.FindName("ProgressFill");
            this.progressTrack = (Border)win.FindName("ProgressTrack");

            this.panelInstallOptions = (StackPanel)win.FindName("PanelInstallOptions");
            this.panelUninstallOptions = (StackPanel)win.FindName("PanelUninstallOptions");
            this.chkDesktop = (CheckBox)win.FindName("ChkDesktop");
            this.chkLaunchAfter = (CheckBox)win.FindName("ChkLaunchAfter");
            this.chkDeleteUserData = (CheckBox)win.FindName("ChkDeleteUserData");

            this.btnPrimary = (Button)win.FindName("BtnPrimary");
            this.btnSecondary = (Button)win.FindName("BtnSecondary");
            this.btnCancel = (Button)win.FindName("BtnCancel");
            this.btnWinClose = (Button)win.FindName("BtnWinClose");
            this.imgLogo = (Image)win.FindName("ImgLogo");

            this.txtPath.Text = "Destino: " + this.targetDir;
            ComputeAndDisplayDiskInfoAsync();

            Border dragHeader = (Border)win.FindName("DragHeader");
            dragHeader.MouseLeftButtonDown += delegate(object s, MouseButtonEventArgs e) {
                if (e.ButtonState == MouseButtonState.Pressed) {
                    try { win.DragMove(); } catch { }
                }
            };

            Button btnMin = (Button)win.FindName("BtnMin");
            btnMin.Click += delegate { win.WindowState = WindowState.Minimized; };

            this.btnWinClose.Click += delegate { if (!isBusy) win.Close(); };

            win.Closing += delegate(object s, System.ComponentModel.CancelEventArgs e) {
                if (isBusy) {
                    e.Cancel = true;
                    txtStatus.Text = "Actualización en progreso: espera unos segundos para evitar archivos incompletos.";
                    txtStatus.Foreground = new SolidColorBrush(Color.FromRgb(251, 191, 36));
                }
            };

            btnCancel.Click += delegate { if (!isBusy) win.Close(); };
            btnSecondary.Click += delegate { if (!isBusy) SwitchToUninstallMode(); };
            btnPrimary.Click += BtnPrimary_Click;

            LoadEmbeddedIcon();

            // Animación fluida de entrada y auto-inicio en modo actualización
            win.Opacity = 0;
            win.Loaded += delegate {
                DoubleAnimation fade = new DoubleAnimation(0, 1, TimeSpan.FromMilliseconds(220));
                fade.EasingFunction = new CubicEase { EasingMode = EasingMode.EaseOut };
                win.BeginAnimation(UIElement.OpacityProperty, fade);
                if (this.isAutoUpdate && File.Exists(this.exePath) && !isBusy) {
                    StartInstallThread(true, false);
                }
            };

            if (uninstallMode) {
                SwitchToUninstallMode();
            } else if (this.isAutoUpdate && File.Exists(this.exePath)) {
                SwitchToAutoUpdateMode();
            } else if (File.Exists(this.exePath)) {
                SwitchToRepairMode();
            } else {
                SwitchToInstallMode();
            }
        }

        public Window MainWindow {
            get { return this.win; }
        }

        private void LoadEmbeddedIcon() {
            try {
                Assembly asm = Assembly.GetExecutingAssembly();
                using (Stream s = asm.GetManifestResourceStream("ThunderClipsIcon")) {
                    if (s != null) {
                        BitmapImage bmp = new BitmapImage();
                        bmp.BeginInit();
                        bmp.StreamSource = s;
                        bmp.CacheOption = BitmapCacheOption.OnLoad;
                        bmp.EndInit();
                        bmp.Freeze();
                        this.imgLogo.Source = bmp;
                        return;
                    }
                }
            } catch { }
        }

        private string ReadInstalledVersion() {
            try {
                string verFile = Path.Combine(this.targetDir, "version.json");
                if (File.Exists(verFile)) {
                    string txt = File.ReadAllText(verFile);
                    Match m = Regex.Match(txt, "\"version\"\\s*:\\s*\"([^\"]+)\"");
                    if (m.Success) return m.Groups[1].Value;
                }
            } catch { }
            return "desconocida";
        }

        private void SwitchToInstallMode() {
            currentAction = "install";
            txtHeading.Text = "Instalar ThunderClips v" + AppVersion;
            txtSubBadge.Visibility = Visibility.Collapsed;
            txtDesc.Text = "Incluye motor multimedia FFmpeg, IA de recorte/subtítulos y Microsoft Edge WebView2 automático. Sin permisos de administrador.";
            panelInstallOptions.Visibility = Visibility.Visible;
            panelUninstallOptions.Visibility = Visibility.Collapsed;
            btnSecondary.Visibility = Visibility.Collapsed;
            btnPrimary.Content = "Instalar v" + AppVersion;
        }

        private void SwitchToAutoUpdateMode() {
            currentAction = "update";
            string verActual = ReadInstalledVersion();
            txtHeading.Text = "Actualizando ThunderClips a v" + AppVersion;
            txtSubBadge.Text = "v" + verActual + "  →  v" + AppVersion + " · Conservando clips, cuenta y ajustes";
            txtSubBadge.Visibility = Visibility.Visible;
            txtDesc.Text = "Aplicando nuevas funciones y mejoras de forma automática sin borrar tu biblioteca ni tu configuración...";
            panelInstallOptions.Visibility = Visibility.Collapsed;
            panelUninstallOptions.Visibility = Visibility.Collapsed;
            btnSecondary.Visibility = Visibility.Collapsed;
            btnPrimary.Content = "Actualizando...";
            chkDesktop.IsChecked = false;
            chkLaunchAfter.IsChecked = true;
        }

        private void SwitchToRepairMode() {
            currentAction = "repair";
            string verActual = ReadInstalledVersion();
            txtHeading.Text = "ThunderClips ya está instalado";
            txtSubBadge.Text = "Instalación detectada: v" + verActual + "  →  Paquete nuevo: v" + AppVersion;
            txtSubBadge.Visibility = Visibility.Visible;
            txtDesc.Text = "Puedes reinstalar o reparar los archivos del programa conservando tus clips y configuración, o desinstalarlo por completo.";
            panelInstallOptions.Visibility = Visibility.Visible;
            panelUninstallOptions.Visibility = Visibility.Collapsed;
            btnSecondary.Visibility = Visibility.Visible;
            btnSecondary.Content = "Desinstalar";
            btnPrimary.Content = "Reinstalar / Reparar";
        }

        private void SwitchToUninstallMode() {
            currentAction = "uninstall";
            string verActual = ReadInstalledVersion();
            txtHeading.Text = "Desinstalar ThunderClips";
            txtSubBadge.Text = "Versión detectada: v" + verActual;
            txtSubBadge.Foreground = new SolidColorBrush(Color.FromRgb(252, 165, 165));
            txtSubBadge.Visibility = Visibility.Visible;
            txtDesc.Text = "Se eliminarán los archivos de la aplicación, accesos directos del Escritorio/Menú Inicio y la entrada del Panel de Control.";
            panelInstallOptions.Visibility = Visibility.Collapsed;
            panelUninstallOptions.Visibility = Visibility.Visible;
            btnSecondary.Visibility = Visibility.Collapsed;
            btnPrimary.Content = "Desinstalar ahora";
        }

        private void BtnPrimary_Click(object sender, RoutedEventArgs e) {
            if (isCompleted) {
                if (currentAction != "uninstall" && chkLaunchAfter.IsChecked == true && File.Exists(this.exePath)) {
                    try {
                        ProcessStartInfo psi = new ProcessStartInfo(this.exePath);
                        psi.WorkingDirectory = this.targetDir;
                        Process.Start(psi);
                    } catch { }
                }
                win.Close();
                return;
            }
            if (isBusy) return;

            if (currentAction == "uninstall") {
                MessageBoxResult r = MessageBox.Show(
                    win,
                    "¿Seguro que deseas desinstalar ThunderClips de este equipo?",
                    "Confirmar desinstalación",
                    MessageBoxButton.YesNo,
                    MessageBoxImage.Warning
                );
                if (r != MessageBoxResult.Yes) return;
                StartUninstallThread(chkDeleteUserData.IsChecked == true);
            } else {
                bool isRepair = (currentAction == "repair");
                StartInstallThread(isRepair, chkDesktop.IsChecked == true);
            }
        }

        private void SetProgress(int pct, string status) {
            win.Dispatcher.BeginInvoke(new Action(delegate {
                int clamped = Math.Max(0, Math.Min(100, pct));
                txtPercent.Text = clamped + "%";
                txtStatus.Text = status;
                double maxW = progressTrack.ActualWidth > 0 ? progressTrack.ActualWidth : 500.0;
                double targetW = maxW * (clamped / 100.0);
                DoubleAnimation anim = new DoubleAnimation(targetW, TimeSpan.FromMilliseconds(160));
                anim.EasingFunction = new CubicEase { EasingMode = EasingMode.EaseOut };
                progressFill.BeginAnimation(FrameworkElement.WidthProperty, anim);
            }));
        }

        private void StopRunningThunderClips() {
            try {
                Process[] procs = Process.GetProcessesByName("ThunderClips");
                foreach (Process p in procs) {
                    try {
                        if (p.Id != Process.GetCurrentProcess().Id) {
                            p.Kill();
                            p.WaitForExit(3000);
                        }
                    } catch { }
                }
            } catch { }
        }

        private static bool IsWebView2Installed() {
            // Verifica que msedgewebview2.exe exista realmente en disco (evita falsos positivos de claves vacías del registro en Sandbox)
            try {
                string[] dirs = new string[] {
                    Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFilesX86), @"Microsoft\EdgeWebView\Application"),
                    Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles), @"Microsoft\EdgeWebView\Application"),
                    Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), @"Microsoft\EdgeWebView\Application"),
                    Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFilesX86), @"Microsoft\Edge\Application")
                };
                foreach (string d in dirs) {
                    if (Directory.Exists(d)) {
                        string[] found = Directory.GetFiles(d, "msedgewebview2.exe", SearchOption.AllDirectories);
                        if (found != null && found.Length > 0) {
                            foreach (string f in found) {
                                try {
                                    if (new FileInfo(f).Length > 100000) return true;
                                } catch { }
                            }
                        }
                    }
                }
            } catch { }
            return false;
        }

        private void EnsureWebView2Runtime() {
            if (IsWebView2Installed()) {
                SetProgress(14, "Motor gráfico Microsoft Edge WebView2 verificado.");
                return;
            }

            SetProgress(6, "Instalando Microsoft Edge WebView2 Runtime...");
            string tempBootstrapper = Path.Combine(Path.GetTempPath(), "TC_WebView2Setup.exe");
            string tempStandalone = Path.Combine(Path.GetTempPath(), "TC_WebView2StandaloneX64.exe");
            bool extracted = false;
            int exitCode = -1;

            try {
                Assembly asm = Assembly.GetExecutingAssembly();
                using (Stream wvStream = asm.GetManifestResourceStream("WebView2Bootstrapper")) {
                    if (wvStream != null) {
                        using (FileStream fs = new FileStream(tempBootstrapper, FileMode.Create, FileAccess.Write)) {
                            wvStream.CopyTo(fs);
                        }
                        extracted = true;
                    }
                }

                if (!extracted) {
                    string localFallback = Path.Combine(this.targetDir, "bin", "MicrosoftEdgeWebView2Setup.exe");
                    if (File.Exists(localFallback)) {
                        File.Copy(localFallback, tempBootstrapper, true);
                        extracted = true;
                    }
                }

                if (extracted && File.Exists(tempBootstrapper)) {
                    ProcessStartInfo psi = new ProcessStartInfo(tempBootstrapper, "/silent /install");
                    psi.CreateNoWindow = true;
                    psi.UseShellExecute = false;
                    Process proc = Process.Start(psi);
                    if (proc != null) {
                        proc.WaitForExit(180000);
                        exitCode = proc.ExitCode;
                    }
                }

                // Si el bootstrapper online falló (común en Windows Sandbox), descargar el instalador Standalone x64 oficial
                if (!IsWebView2Installed()) {
                    SetProgress(10, "Descargando WebView2 Runtime Standalone de Microsoft...");
                    ServicePointManager.SecurityProtocol = (SecurityProtocolType)3072 | SecurityProtocolType.Tls12;
                    using (WebClient wc = new WebClient()) {
                        wc.Headers.Add("User-Agent", "ThunderClipsSetup/0.3.2");
                        wc.DownloadProgressChanged += delegate(object s, DownloadProgressChangedEventArgs ev) {
                            int p = 10 + (int)(ev.ProgressPercentage * 0.08);
                            SetProgress(p, "Descargando Microsoft Edge WebView2 (" + ev.ProgressPercentage + "%)...");
                        };
                        System.Threading.ManualResetEventSlim done = new System.Threading.ManualResetEventSlim(false);
                        Exception dlErr = null;
                        wc.DownloadFileCompleted += delegate(object s, System.ComponentModel.AsyncCompletedEventArgs ev) {
                            dlErr = ev.Error;
                            done.Set();
                        };
                        wc.DownloadFileAsync(new Uri("https://go.microsoft.com/fwlink/?linkid=2124701"), tempStandalone);
                        done.Wait(240000);
                        if (dlErr == null && File.Exists(tempStandalone)) {
                            SetProgress(18, "Instalando Microsoft Edge WebView2 Runtime...");
                            ProcessStartInfo psiSt = new ProcessStartInfo(tempStandalone, "/silent /install");
                            psiSt.CreateNoWindow = true;
                            psiSt.UseShellExecute = false;
                            Process procSt = Process.Start(psiSt);
                            if (procSt != null) {
                                procSt.WaitForExit(240000);
                                exitCode = procSt.ExitCode;
                            }
                        }
                    }
                }
            } catch {
            } finally {
                try { if (File.Exists(tempBootstrapper)) File.Delete(tempBootstrapper); } catch { }
                try { if (File.Exists(tempStandalone)) File.Delete(tempStandalone); } catch { }
            }

            SetProgress(20, IsWebView2Installed() ? "Microsoft Edge WebView2 Runtime instalado con éxito." : "WebView2 no detectado (código " + exitCode + "), continuando...");
        }

        private void ComputeAndDisplayDiskInfoAsync() {
            if (this.txtDiskInfo == null) return;
            ThreadPool.QueueUserWorkItem(delegate {
                long totalUncompressed = 0;
                try {
                    Assembly asm = Assembly.GetExecutingAssembly();
                    using (Stream resStream = asm.GetManifestResourceStream("ThunderClipsPayload")) {
                        if (resStream != null) {
                            using (ZipArchive archive = new ZipArchive(resStream, ZipArchiveMode.Read, false)) {
                                foreach (ZipArchiveEntry entry in archive.Entries) {
                                    totalUncompressed += Math.Max(0, entry.Length);
                                }
                            }
                        } else {
                            string baseDir = AppDomain.CurrentDomain.BaseDirectory;
                            string releaseZipName = "ThunderClips_v" + AppVersion + "_Release.zip";
                            string zipPath = Path.Combine(baseDir, releaseZipName);
                            if (File.Exists(zipPath)) {
                                using (ZipArchive archive = ZipFile.OpenRead(zipPath)) {
                                    foreach (ZipArchiveEntry entry in archive.Entries) {
                                        totalUncompressed += Math.Max(0, entry.Length);
                                    }
                                }
                            }
                        }
                    }
                } catch { }

                this.requiredInstallBytes = totalUncompressed;
                long freeBytes = -1;
                string root = "C:\\";
                try {
                    root = Path.GetPathRoot(Path.GetFullPath(this.targetDir));
                    DriveInfo di = new DriveInfo(root);
                    if (di.IsReady) freeBytes = di.AvailableFreeSpace;
                } catch { }

                double mbReq = totalUncompressed > 0 ? Math.Round(totalUncompressed / (1024.0 * 1024.0), 0) : 0;
                double gbFree = freeBytes >= 0 ? Math.Round(freeBytes / (1024.0 * 1024.0 * 1024.0), 1) : -1;
                bool pocoEspacio = (freeBytes >= 0 && totalUncompressed > 0 && freeBytes < (totalUncompressed + 150L * 1024L * 1024L));

                string msg = "";
                if (mbReq > 0 && gbFree >= 0) {
                    msg = "Espacio necesario: ~" + mbReq.ToString("0") + " MB  ·  Disponible en " + root + ": " + gbFree.ToString("0.0") + " GB";
                } else if (gbFree >= 0) {
                    msg = "Espacio disponible en " + root + ": " + gbFree.ToString("0.0") + " GB";
                } else {
                    msg = "Listo para instalar en " + root;
                }
                if (pocoEspacio) {
                    msg = "⚠ Espacio ajustado (" + gbFree.ToString("0.0") + " GB libres; requiere ~" + mbReq.ToString("0") + " MB)";
                }

                win.Dispatcher.BeginInvoke(new Action(delegate {
                    if (this.txtDiskInfo != null) {
                        this.txtDiskInfo.Text = msg;
                        this.txtDiskInfo.Foreground = pocoEspacio
                            ? new SolidColorBrush(Color.FromRgb(251, 191, 36))
                            : new SolidColorBrush(Color.FromRgb(148, 163, 184));
                    }
                }));
            });
        }

        private static void WriteEntryAtomicWithRetry(ZipArchiveEntry entry, string destPath) {
            string tmpPath = destPath + ".tcnew";
            try { if (File.Exists(tmpPath)) File.Delete(tmpPath); } catch { }
            try {
                byte[] buffer = new byte[262144];
                using (Stream src = entry.Open())
                using (FileStream dst = new FileStream(tmpPath, FileMode.Create, FileAccess.Write, FileShare.None, 262144)) {
                    int read;
                    while ((read = src.Read(buffer, 0, buffer.Length)) > 0) {
                        dst.Write(buffer, 0, read);
                    }
                }
                int intentos = 0;
                while (true) {
                    try {
                        if (File.Exists(destPath)) File.Delete(destPath);
                        File.Move(tmpPath, destPath);
                        break;
                    } catch (IOException) {
                        intentos++;
                        if (intentos >= 6) throw;
                        Thread.Sleep(400);
                    } catch (UnauthorizedAccessException) {
                        intentos++;
                        if (intentos >= 6) throw;
                        Thread.Sleep(400);
                    }
                }
            } catch {
                try { if (File.Exists(tmpPath)) File.Delete(tmpPath); } catch { }
                throw;
            }
        }

        private void ExtractArchiveWithProgress(ZipArchive archive, string destDir, int startPct, int endPct) {
            string fullTarget = Path.GetFullPath(destDir);
            if (!fullTarget.EndsWith(Path.DirectorySeparatorChar.ToString())) {
                fullTarget += Path.DirectorySeparatorChar;
            }

            int total = Math.Max(1, archive.Entries.Count);
            int idx = 0;
            System.Collections.Generic.List<ZipArchiveEntry> diferidos = new System.Collections.Generic.List<ZipArchiveEntry>();
            foreach (ZipArchiveEntry entry in archive.Entries) {
                string rel = entry.FullName.Replace('/', Path.DirectorySeparatorChar);
                if (string.Equals(rel, "ThunderClips.exe", StringComparison.OrdinalIgnoreCase) ||
                    string.Equals(rel, "version.json", StringComparison.OrdinalIgnoreCase)) {
                    diferidos.Add(entry);
                    continue;
                }
                idx++;
                string destPath = Path.GetFullPath(Path.Combine(fullTarget, rel));
                if (!destPath.StartsWith(fullTarget, StringComparison.OrdinalIgnoreCase)) continue;

                if ((string.Equals(rel, ".env", StringComparison.OrdinalIgnoreCase) ||
                     string.Equals(rel, "user_session.tc", StringComparison.OrdinalIgnoreCase)) &&
                    File.Exists(destPath)) {
                    continue;
                }

                if (string.IsNullOrEmpty(entry.Name)) {
                    Directory.CreateDirectory(destPath);
                } else {
                    string parentDir = Path.GetDirectoryName(destPath);
                    if (!string.IsNullOrEmpty(parentDir)) Directory.CreateDirectory(parentDir);
                    WriteEntryAtomicWithRetry(entry, destPath);
                }

                if (idx % 25 == 0 || idx == total) {
                    int pct = startPct + (int)(((double)idx / total) * (endPct - startPct));
                    SetProgress(pct, "Extrayendo archivos (" + idx + " / " + total + ")...");
                }
            }
            // Escribir ThunderClips.exe y version.json al final: si hubo corte previo, version.json mantiene la versión anterior
            foreach (ZipArchiveEntry entry in diferidos) {
                idx++;
                string rel = entry.FullName.Replace('/', Path.DirectorySeparatorChar);
                string destPath = Path.GetFullPath(Path.Combine(fullTarget, rel));
                if (!destPath.StartsWith(fullTarget, StringComparison.OrdinalIgnoreCase)) continue;
                string parentDir = Path.GetDirectoryName(destPath);
                if (!string.IsNullOrEmpty(parentDir)) Directory.CreateDirectory(parentDir);
                WriteEntryAtomicWithRetry(entry, destPath);
                SetProgress(endPct, "Finalizando binarios principales (" + idx + " / " + total + ")...");
            }
        }

        private void ExtractZipWithProgress(string zipPath, string destDir, int startPct, int endPct) {
            using (ZipArchive archive = ZipFile.OpenRead(zipPath)) {
                ExtractArchiveWithProgress(archive, destDir, startPct, endPct);
            }
        }

        private static long ComputeFolderSizeKb(string dir) {
            long bytes = 0;
            try {
                foreach (string f in Directory.GetFiles(dir, "*", SearchOption.AllDirectories)) {
                    try { bytes += new FileInfo(f).Length; } catch { }
                }
            } catch { }
            return Math.Max(1, bytes / 1024);
        }

        private void CreateShortcutsAndUninstallEntry(bool createDesktopShortcut) {
            string icoPath = Path.Combine(this.targetDir, "assets", "icon.ico");
            string uninstallExe = Path.Combine(this.targetDir, "Uninstall.exe");

            try {
                string selfExe = Assembly.GetExecutingAssembly().Location;
                if (!string.Equals(Path.GetFullPath(selfExe), Path.GetFullPath(uninstallExe), StringComparison.OrdinalIgnoreCase)) {
                    File.Copy(selfExe, uninstallExe, true);
                }
            } catch { }

            Type shellType = Type.GetTypeFromProgID("WScript.Shell");
            if (shellType != null) {
                dynamic shell = Activator.CreateInstance(shellType);

                if (createDesktopShortcut) {
                    string desktop = Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory);
                    dynamic dShortcut = shell.CreateShortcut(Path.Combine(desktop, AppName + ".lnk"));
                    dShortcut.TargetPath = this.exePath;
                    dShortcut.WorkingDirectory = this.targetDir;
                    dShortcut.Description = AppDisplayName;
                    if (File.Exists(icoPath)) dShortcut.IconLocation = icoPath;
                    dShortcut.Save();
                }

                string programs = Environment.GetFolderPath(Environment.SpecialFolder.Programs);
                string startFolder = Path.Combine(programs, AppName);
                Directory.CreateDirectory(startFolder);

                dynamic pShortcut = shell.CreateShortcut(Path.Combine(startFolder, AppName + ".lnk"));
                pShortcut.TargetPath = this.exePath;
                pShortcut.WorkingDirectory = this.targetDir;
                pShortcut.Description = AppDisplayName;
                if (File.Exists(icoPath)) pShortcut.IconLocation = icoPath;
                pShortcut.Save();

                if (File.Exists(uninstallExe)) {
                    dynamic uShortcut = shell.CreateShortcut(Path.Combine(startFolder, "Desinstalar " + AppName + ".lnk"));
                    uShortcut.TargetPath = uninstallExe;
                    uShortcut.Arguments = "/uninstall";
                    uShortcut.WorkingDirectory = this.targetDir;
                    if (File.Exists(icoPath)) uShortcut.IconLocation = icoPath;
                    uShortcut.Save();
                }
            }

            try {
                long sizeKb = ComputeFolderSizeKb(this.targetDir);
                using (RegistryKey key = Registry.CurrentUser.CreateSubKey(UninstallRegKey)) {
                    if (key != null) {
                        key.SetValue("DisplayName", AppDisplayName, RegistryValueKind.String);
                        key.SetValue("DisplayVersion", AppVersion, RegistryValueKind.String);
                        key.SetValue("Publisher", AppPublisher, RegistryValueKind.String);
                        if (File.Exists(icoPath)) key.SetValue("DisplayIcon", icoPath, RegistryValueKind.String);
                        key.SetValue("InstallLocation", this.targetDir, RegistryValueKind.String);
                        key.SetValue("UninstallString", "\"" + uninstallExe + "\" /uninstall", RegistryValueKind.String);
                        key.SetValue("QuietUninstallString", "\"" + uninstallExe + "\" /uninstall", RegistryValueKind.String);
                        key.SetValue("ModifyPath", "\"" + uninstallExe + "\"", RegistryValueKind.String);
                        key.SetValue("EstimatedSize", (int)Math.Min(int.MaxValue, sizeKb), RegistryValueKind.DWord);
                        key.SetValue("InstallDate", DateTime.Now.ToString("yyyyMMdd"), RegistryValueKind.String);
                        key.SetValue("NoModify", 0, RegistryValueKind.DWord);
                        key.SetValue("NoRepair", 0, RegistryValueKind.DWord);
                    }
                }
            } catch { }
        }

        private void StartInstallThread(bool isRepair, bool createDesktop) {
            isBusy = true;
            btnPrimary.IsEnabled = false;
            btnSecondary.IsEnabled = false;
            btnCancel.IsEnabled = false;
            if (btnWinClose != null) btnWinClose.IsEnabled = false;
            chkDesktop.IsEnabled = false;
            chkLaunchAfter.IsEnabled = false;

            ThreadPool.QueueUserWorkItem(delegate {
                string tempZip = null;
                string markerFile = Path.Combine(this.targetDir, ".update_in_progress");
                try {
                    SetProgress(3, isRepair ? "Preparando reparación / actualización..." : "Preparando instalación...");
                    if (this.requiredInstallBytes > 0) {
                        try {
                            string rootChk = Path.GetPathRoot(Path.GetFullPath(this.targetDir));
                            DriveInfo diChk = new DriveInfo(rootChk);
                            if (diChk.IsReady && diChk.AvailableFreeSpace < this.requiredInstallBytes + (50L * 1024L * 1024L)) {
                                double mbNeed = Math.Round((this.requiredInstallBytes + 50L * 1024L * 1024L) / (1024.0 * 1024.0), 0);
                                double mbHave = Math.Round(diChk.AvailableFreeSpace / (1024.0 * 1024.0), 0);
                                throw new IOException("Espacio insuficiente en " + rootChk + " (" + mbHave + " MB libres, se requieren ~" + mbNeed + " MB). Libera espacio e inténtalo de nuevo.");
                            }
                        } catch (IOException) { throw; } catch { }
                    }
                    StopRunningThunderClips();

                    if (!Directory.Exists(this.targetDir)) Directory.CreateDirectory(this.targetDir);
                    try { File.WriteAllText(markerFile, AppVersion); } catch { }

                    EnsureWebView2Runtime();

                    SetProgress(20, "Desempaquetando ThunderClips v" + AppVersion + "...");
                    Assembly asm = Assembly.GetExecutingAssembly();
                    using (Stream resStream = asm.GetManifestResourceStream("ThunderClipsPayload")) {
                        if (resStream != null) {
                            using (ZipArchive archive = new ZipArchive(resStream, ZipArchiveMode.Read, false)) {
                                ExtractArchiveWithProgress(archive, this.targetDir, 22, 92);
                            }
                        } else {
                            string baseDir = AppDomain.CurrentDomain.BaseDirectory;
                            string releaseZipName = "ThunderClips_v" + AppVersion + "_Release.zip";
                            string zipPath = Path.Combine(baseDir, releaseZipName);
                            if (!File.Exists(zipPath)) {
                                string altZip = Path.Combine(baseDir, "installer_output", releaseZipName);
                                if (File.Exists(altZip)) zipPath = altZip;
                            }
                            if (!File.Exists(zipPath)) {
                                throw new FileNotFoundException("No se encontró el paquete de instalación " + releaseZipName);
                            }
                            ExtractZipWithProgress(zipPath, this.targetDir, 22, 92);
                        }
                    }

                    SetProgress(95, "Creando accesos directos y registrando desinstalador...");
                    CreateShortcutsAndUninstallEntry(createDesktop);

                    try { if (File.Exists(markerFile)) File.Delete(markerFile); } catch { }
                    try {
                        string pendingMeta = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData), AppName, "pending_update.json");
                        if (File.Exists(pendingMeta)) File.Delete(pendingMeta);
                    } catch { }

                    SetProgress(100, this.isAutoUpdate ? "¡Actualizado a v" + AppVersion + "! Abriendo ThunderClips..." : (isRepair ? "¡Reparación completada con éxito!" : "¡ThunderClips v" + AppVersion + " instalado con éxito!"));

                    win.Dispatcher.BeginInvoke(new Action(delegate {
                        isBusy = false;
                        isCompleted = true;
                        txtHeading.Text = this.isAutoUpdate ? "¡ThunderClips v" + AppVersion + " listo!" : (isRepair ? "¡ThunderClips reparado!" : "¡Instalación completada!");
                        txtStatus.Foreground = new SolidColorBrush(Color.FromRgb(134, 239, 172));
                        btnPrimary.Content = (chkLaunchAfter.IsChecked == true) ? "Abrir ThunderClips" : "Finalizar";
                        btnPrimary.IsEnabled = true;
                        btnCancel.Content = "Cerrar";
                        btnCancel.IsEnabled = true;
                        if (btnWinClose != null) btnWinClose.IsEnabled = true;

                        if (this.isAutoUpdate && File.Exists(this.exePath)) {
                            try {
                                ProcessStartInfo psi = new ProcessStartInfo(this.exePath);
                                psi.WorkingDirectory = this.targetDir;
                                Process.Start(psi);
                            } catch { }
                            win.Close();
                        }
                    }));
                } catch (Exception ex) {
                    win.Dispatcher.BeginInvoke(new Action(delegate {
                        isBusy = false;
                        txtStatus.Text = "Error: " + ex.Message;
                        txtStatus.Foreground = new SolidColorBrush(Color.FromRgb(252, 165, 165));
                        MessageBox.Show(win, "Error durante la instalación:\n" + ex.Message, "Error", MessageBoxButton.OK, MessageBoxImage.Error);
                        btnPrimary.IsEnabled = true;
                        btnCancel.IsEnabled = true;
                        if (btnWinClose != null) btnWinClose.IsEnabled = true;
                        chkDesktop.IsEnabled = true;
                        chkLaunchAfter.IsEnabled = true;
                    }));
                } finally {
                    if (tempZip != null) {
                        try { File.Delete(tempZip); } catch { }
                    }
                }
            });
        }

        private void StartUninstallThread(bool deleteUserData) {
            isBusy = true;
            btnPrimary.IsEnabled = false;
            btnCancel.IsEnabled = false;
            chkDeleteUserData.IsEnabled = false;

            ThreadPool.QueueUserWorkItem(delegate {
                try {
                    SetProgress(15, "Cerrando procesos activos de ThunderClips...");
                    StopRunningThunderClips();

                    SetProgress(35, "Eliminando accesos directos...");
                    try {
                        string desktopLink = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory), AppName + ".lnk");
                        if (File.Exists(desktopLink)) File.Delete(desktopLink);
                    } catch { }
                    try {
                        string programs = Environment.GetFolderPath(Environment.SpecialFolder.Programs);
                        string legacyLink = Path.Combine(programs, AppName + ".lnk");
                        if (File.Exists(legacyLink)) File.Delete(legacyLink);
                        string startFolder = Path.Combine(programs, AppName);
                        if (Directory.Exists(startFolder)) Directory.Delete(startFolder, true);
                    } catch { }

                    SetProgress(55, "Limpiando registro de Panel de Control...");
                    try { Registry.CurrentUser.DeleteSubKeyTree(UninstallRegKey, false); } catch { }

                    if (deleteUserData) {
                        try {
                            string appDataTc = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData), AppName);
                            if (Directory.Exists(appDataTc)) Directory.Delete(appDataTc, true);
                        } catch { }
                    }

                    SetProgress(78, "Eliminando archivos de la aplicación...");
                    if (Directory.Exists(this.targetDir)) {
                        foreach (string dir in Directory.GetDirectories(this.targetDir)) {
                            string name = Path.GetFileName(dir);
                            if (!deleteUserData && string.Equals(name, "workspace", StringComparison.OrdinalIgnoreCase)) continue;
                            try { Directory.Delete(dir, true); } catch { }
                        }
                        foreach (string file in Directory.GetFiles(this.targetDir)) {
                            string name = Path.GetFileName(file);
                            if (!deleteUserData && string.Equals(name, ".env", StringComparison.OrdinalIgnoreCase)) continue;
                            if (string.Equals(name, "Uninstall.exe", StringComparison.OrdinalIgnoreCase)) continue;
                            try { File.Delete(file); } catch { }
                        }
                    }

                    SetProgress(100, "ThunderClips se ha desinstalado correctamente.");

                    try {
                        string selfExe = Path.GetFullPath(Assembly.GetExecutingAssembly().Location);
                        string selfDir = Path.GetDirectoryName(selfExe);
                        if (string.Equals(selfDir.TrimEnd('\\'), Path.GetFullPath(this.targetDir).TrimEnd('\\'), StringComparison.OrdinalIgnoreCase)) {
                            string cmd = deleteUserData
                                ? "/c ping 127.0.0.1 -n 3 >nul & del /f /q \"" + selfExe + "\" & rmdir /s /q \"" + this.targetDir + "\""
                                : "/c ping 127.0.0.1 -n 3 >nul & del /f /q \"" + selfExe + "\" & rmdir \"" + this.targetDir + "\" 2>nul";
                            ProcessStartInfo psi = new ProcessStartInfo("cmd.exe", cmd);
                            psi.CreateNoWindow = true;
                            psi.UseShellExecute = false;
                            Process.Start(psi);
                        } else if (deleteUserData && Directory.Exists(this.targetDir)) {
                            try { Directory.Delete(this.targetDir, true); } catch { }
                        }
                    } catch { }

                    win.Dispatcher.BeginInvoke(new Action(delegate {
                        isBusy = false;
                        isCompleted = true;
                        txtHeading.Text = "Desinstalación completada";
                        txtStatus.Foreground = new SolidColorBrush(Color.FromRgb(134, 239, 172));
                        btnPrimary.Content = "Finalizar";
                        btnPrimary.IsEnabled = true;
                        btnCancel.Visibility = Visibility.Collapsed;
                    }));
                } catch (Exception ex) {
                    win.Dispatcher.BeginInvoke(new Action(delegate {
                        isBusy = false;
                        txtStatus.Text = "Error: " + ex.Message;
                        MessageBox.Show(win, "Error al desinstalar:\n" + ex.Message, "Error", MessageBoxButton.OK, MessageBoxImage.Error);
                        btnPrimary.IsEnabled = true;
                        btnCancel.IsEnabled = true;
                    }));
                }
            });
        }

        [STAThread]
        public static void Main(string[] args) {
            bool uninstall = false;
            bool autoUpdate = false;
            if (args != null) {
                foreach (string a in args) {
                    string low = (a ?? "").Trim().ToLowerInvariant();
                    if (low == "/uninstall" || low == "--uninstall" || low == "-uninstall") {
                        uninstall = true;
                    } else if (low == "/update" || low == "--update" || low == "-update" || low == "/sp-") {
                        autoUpdate = true;
                    }
                }
            }
            Application app = new Application();
            InstallerApp inst = new InstallerApp(uninstall, autoUpdate);
            app.Run(inst.MainWindow);
        }
    }
}
